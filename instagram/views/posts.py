import logging
from datetime import timedelta

from django.core.cache import cache
from django.db.models.functions import Cast
from django.utils import timezone
from django_filters.rest_framework import DjangoFilterBackend
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter
from drf_spectacular.utils import OpenApiResponse
from drf_spectacular.utils import extend_schema
from kombu.exceptions import OperationalError
from pgvector.django import HalfVectorField
from pgvector.django import L2Distance
from rest_framework import filters
from rest_framework import status
from rest_framework.generics import ListAPIView
from rest_framework.generics import ListCreateAPIView
from rest_framework.generics import RetrieveAPIView
from rest_framework.permissions import IsAuthenticatedOrReadOnly
from rest_framework.response import Response

from archive_requests.models import PostArchiveRequest
from archive_requests.tasks import process_post_archive_request
from core.utils.openai import generate_text_embedding
from core.utils.view_tracking import get_client_ip
from core.utils.view_tracking import should_count_view
from instagram.models import Post
from instagram.paginations import PostAISearchCursorPagination
from instagram.paginations import PostCursorPagination
from instagram.paginations import SimilarCursorPagination
from instagram.schemas import post_archive_schema
from instagram.serializers.posts import CreatePostSerializer
from instagram.serializers.posts import PostDetailSerializer
from instagram.serializers.posts import PostListSerializer
from instagram.tasks.post import increment_post_view_count
from instagram.views.mixins import CachedListMixin
from instagram.views.mixins import build_cache_key
from instagram.views.mixins import build_canonical_cache_key

logger = logging.getLogger(__name__)


class PostListView(CachedListMixin, ListCreateAPIView):
    cache_prefix = "post_list"
    view_count_cache_ttl = 300
    cache_query_params = (
        "page_size",
        "cursor",
        "search",
        "user",
        "variant",
        "ordering",
    )
    queryset = Post.objects.all().order_by("-created_at")
    serializer_class = PostListSerializer
    pagination_class = PostCursorPagination
    permission_classes = [IsAuthenticatedOrReadOnly]
    MAX_POST_ARCHIVES_PER_DAY = 1000

    filter_backends = [
        filters.SearchFilter,
        DjangoFilterBackend,
        filters.OrderingFilter,
    ]
    search_fields = ["user__username", "user__full_name", "user__biography", "caption"]
    filterset_fields = ["user", "variant"]
    ordering_fields = ["created_at", "updated_at", "post_created_at", "view_count"]
    ordering = "-post_created_at"

    def get_serializer_class(self):
        """Use CreatePostSerializer for POST and PostListSerializer for GET."""
        if self.request.method == "POST":
            return CreatePostSerializer
        return PostListSerializer

    def get_cache_key(self, request):
        return build_canonical_cache_key(
            self.cache_prefix,
            request,
            self.cache_query_params,
        )

    def get_cache_ttl(self, request) -> int:
        if getattr(self.paginator, "_using_offset_cursor", False):
            return self.view_count_cache_ttl
        return self.cache_ttl

    def get_queryset(self):
        return Post.list_queryset()

    def hydrate_popular_page(self, pks: list[str]) -> list[Post]:
        """Load lean list records for selected primary keys while preserving order."""
        by_id = {post.id: post for post in Post.list_queryset().filter(id__in=pks)}
        return [by_id[pk] for pk in pks if pk in by_id]

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="ordering",
                type=OpenApiTypes.STR,
                location=OpenApiParameter.QUERY,
                required=False,
                description=(
                    "Sort field: created_at, -created_at, updated_at, -updated_at, "
                    "post_created_at, -post_created_at (default), view_count, or "
                    "-view_count. Primary view_count ordering caps pagination at "
                    "200 results without exposing view counts."
                ),
            ),
        ],
        responses={
            200: PostListSerializer(many=True),
            404: OpenApiResponse(description="Invalid cursor"),
        },
    )
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)

    @post_archive_schema
    def post(self, request, *args, **kwargs):
        return super().post(request, *args, **kwargs)

    def create(self, request, *args, **kwargs):
        """Validate the payload and queue it for archiving.

        The post is saved by the process_post_archive_request Celery task, so
        the response only carries the id and status of the logged request.
        """
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        since = timezone.now() - timedelta(hours=24)
        recent_archives = PostArchiveRequest.count_recent_archives(request.user, since)
        if recent_archives >= self.MAX_POST_ARCHIVES_PER_DAY:
            PostArchiveRequest.log(
                request,
                data,
                status=PostArchiveRequest.STATUS_REJECTED,
                response_status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            )
            limit = self.MAX_POST_ARCHIVES_PER_DAY
            return Response(
                {
                    "detail": (
                        f"You have reached the limit of {limit} post archives "
                        "in the last 24 hours. Please try again later."
                    ),
                },
                status=status.HTTP_429_TOO_MANY_REQUESTS,
            )

        archive_request = PostArchiveRequest.log(
            request,
            data,
            status=PostArchiveRequest.STATUS_PENDING,
            response_status_code=status.HTTP_202_ACCEPTED,
        )
        try:
            process_post_archive_request.delay(archive_request.pk, data)
        except OperationalError as exc:
            logger.exception(
                "Could not queue post archive request %s",
                archive_request.pk,
            )
            archive_request.response_status_code = status.HTTP_503_SERVICE_UNAVAILABLE
            archive_request.save(update_fields=["response_status_code", "updated_at"])
            archive_request.mark_failed(exc, error_code="BROKER_UNAVAILABLE")
            return Response(
                {"detail": "Post archiving service is temporarily unavailable."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        return Response(
            {"id": archive_request.pk, "status": archive_request.status},
            status=status.HTTP_202_ACCEPTED,
        )


class PostDetailView(RetrieveAPIView):
    queryset = Post.objects.all()
    serializer_class = PostDetailSerializer
    permission_classes = [IsAuthenticatedOrReadOnly]
    lookup_field = "id"

    def get_queryset(self):
        return Post.detail_queryset()

    def retrieve(self, request, *args, **kwargs):
        """Retrieve post detail with 30-second caching."""
        post_id = kwargs.get(self.lookup_field)
        cache_key = build_cache_key("post_detail", request)

        # Try to get cached response
        cached_response = cache.get(cache_key)
        if cached_response is not None:
            if should_count_view("post", post_id, get_client_ip(request)):
                increment_post_view_count.delay(post_id)
            return Response(cached_response)

        # Get the post instance
        instance = self.get_object()
        serializer = self.get_serializer(instance)
        data = serializer.data

        # Cache the response for 30 seconds
        cache.set(cache_key, data, 30)

        if should_count_view("post", post_id, get_client_ip(request)):
            increment_post_view_count.delay(post_id)

        return Response(data)


class PostAISearchView(ListAPIView):
    """AI-powered semantic search endpoint for posts using embeddings."""

    serializer_class = PostListSerializer
    pagination_class = PostAISearchCursorPagination
    permission_classes = [IsAuthenticatedOrReadOnly]

    def get_queryset(self):
        # Get search query from request
        search_query = self.request.query_params.get("text", "").strip()

        if not search_query:
            # Return empty queryset if no search query provided
            return Post.objects.none()

        # Generate embedding for search query
        query_embedding, _ = generate_text_embedding(search_query)

        # Filter posts with embeddings and order by similarity
        return (
            Post.list_queryset()
            .filter(embedding__isnull=False)
            .annotate(
                similarity_score=1 - L2Distance("embedding", query_embedding),
            )
            .order_by("-similarity_score")
        )

    def get(self, request, *args, **kwargs):
        if not self.request.query_params.get("text"):
            return Response(
                {"error": "Text parameter is required"},
                status=400,
            )

        return super().get(request, *args, **kwargs)


class PostSimilarView(CachedListMixin, ListAPIView):
    """Get similar posts based on embedding similarity using L2Distance."""

    cache_prefix = "post_similar"
    serializer_class = PostListSerializer
    pagination_class = SimilarCursorPagination
    permission_classes = [IsAuthenticatedOrReadOnly]

    def get_cache_key(self, request):
        return build_cache_key(self.cache_prefix, request)

    @extend_schema(
        summary="Get similar posts",
        description=(
            "Retrieve posts similar to the specified post based on embedding "
            "similarity using L2Distance. Only returns posts that have embeddings."
        ),
        responses={
            200: PostListSerializer(many=True),
            404: OpenApiResponse(description="Invalid cursor"),
        },
    )
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)

    def get_queryset(self):
        post_id = self.kwargs.get("id")
        embedding = (
            Post.objects.filter(id=post_id).values_list("embedding", flat=True).first()
        )
        if embedding is None:
            return Post.objects.none()

        distance = L2Distance(
            Cast("embedding", HalfVectorField(dimensions=1536)),
            embedding,
        )
        return (
            Post.list_queryset()
            .filter(embedding__isnull=False)
            .exclude(id=post_id)
            .order_by(distance, "id")
        )

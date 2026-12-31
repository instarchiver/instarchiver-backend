import logging
from datetime import timedelta

from django.db.models import Exists
from django.db.models import OuterRef
from django.db.models import Prefetch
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

from archive_requests.models import StoryArchiveRequest
from archive_requests.tasks import process_story_archive_request
from core.utils.view_tracking import get_client_ip
from core.utils.view_tracking import should_count_view
from instagram.constants import DETAIL_USER_DEFERRED
from instagram.constants import LIST_USER_DEFERRED
from instagram.constants import STORY_FIELDS
from instagram.models import Story
from instagram.models import User as InstagramUser
from instagram.paginations import SimilarCursorPagination
from instagram.paginations import StoryCursorPagination
from instagram.schemas import story_archive_schema
from instagram.serializers.stories import CreateStorySerializer
from instagram.serializers.stories import StoryDetailSerializer
from instagram.serializers.stories import StoryListSerializer
from instagram.tasks.story import increment_story_view_count
from instagram.views.mixins import CachedListMixin
from instagram.views.mixins import build_canonical_cache_key

logger = logging.getLogger(__name__)


def _annotated_users():
    """Instagram users annotated with has_stories and has_history.

    Returns:
        QuerySet: InstagramUser queryset for prefetching story.user
    """
    return InstagramUser.objects.annotate(
        has_stories=Exists(Story.objects.filter(user=OuterRef("pk"))),
        has_history=Exists(
            InstagramUser.history.model.objects.filter(uuid=OuterRef("pk")),
        ),
    )


class StoryListView(CachedListMixin, ListCreateAPIView):
    cache_prefix = "story_list"
    view_count_cache_ttl = 300
    cache_query_params = ("page_size", "cursor", "search", "user", "ordering")
    serializer_class = StoryListSerializer
    pagination_class = StoryCursorPagination
    permission_classes = [IsAuthenticatedOrReadOnly]
    MAX_STORY_ARCHIVES_PER_DAY = 1000

    filter_backends = [
        filters.SearchFilter,
        DjangoFilterBackend,
        filters.OrderingFilter,
    ]
    search_fields = ["user__username", "user__full_name", "user__biography"]
    filterset_fields = ["user"]
    ordering_fields = ["created_at", "view_count"]
    ordering = "-created_at"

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
        users = _annotated_users().defer(*LIST_USER_DEFERRED)
        return Story.objects.only(*STORY_FIELDS).prefetch_related(
            Prefetch("user", queryset=users),
        )

    def get_serializer_class(self):
        """Use CreateStorySerializer for POST and StoryListSerializer for GET."""
        if self.request.method == "POST":
            return CreateStorySerializer
        return StoryListSerializer

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="ordering",
                type=OpenApiTypes.STR,
                location=OpenApiParameter.QUERY,
                required=False,
                description=(
                    "Sort field: created_at, -created_at (default), view_count, or "
                    "-view_count. Primary view_count ordering caps pagination at "
                    "200 results without exposing view counts."
                ),
            ),
        ],
        responses={
            200: StoryListSerializer(many=True),
            404: OpenApiResponse(description="Invalid cursor"),
        },
    )
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)

    @story_archive_schema
    def post(self, request, *args, **kwargs):
        return super().post(request, *args, **kwargs)

    def create(self, request, *args, **kwargs):
        """Validate the payload and queue it for archiving.

        The story is saved by the process_story_archive_request Celery task, so
        the response only carries the id and status of the logged request.
        """
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        since = timezone.now() - timedelta(hours=24)
        recent_archives = StoryArchiveRequest.count_recent_archives(request.user, since)
        if recent_archives >= self.MAX_STORY_ARCHIVES_PER_DAY:
            StoryArchiveRequest.log(
                request,
                data,
                status=StoryArchiveRequest.STATUS_REJECTED,
                response_status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            )
            limit = self.MAX_STORY_ARCHIVES_PER_DAY
            return Response(
                {
                    "detail": (
                        f"You have reached the limit of {limit} story archives "
                        "in the last 24 hours. Please try again later."
                    ),
                },
                status=status.HTTP_429_TOO_MANY_REQUESTS,
            )

        archive_request = StoryArchiveRequest.log(
            request,
            data,
            status=StoryArchiveRequest.STATUS_PENDING,
            response_status_code=status.HTTP_202_ACCEPTED,
        )
        try:
            process_story_archive_request.delay(archive_request.pk, data)
        except OperationalError as exc:
            logger.exception(
                "Could not queue story archive request %s",
                archive_request.pk,
            )
            archive_request.response_status_code = status.HTTP_503_SERVICE_UNAVAILABLE
            archive_request.save(update_fields=["response_status_code", "updated_at"])
            archive_request.mark_failed(exc, error_code="BROKER_UNAVAILABLE")
            return Response(
                {"detail": "Story archiving service is temporarily unavailable."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        return Response(
            {"id": archive_request.pk, "status": archive_request.status},
            status=status.HTTP_202_ACCEPTED,
        )


class StoryDetailView(RetrieveAPIView):
    serializer_class = StoryDetailSerializer
    permission_classes = [IsAuthenticatedOrReadOnly]
    lookup_field = "story_id"

    def get_queryset(self):
        users = _annotated_users().defer(*DETAIL_USER_DEFERRED)
        return Story.objects.only(*STORY_FIELDS).prefetch_related(
            Prefetch("user", queryset=users),
        )

    def retrieve(self, request, *args, **kwargs):
        response = super().retrieve(request, *args, **kwargs)
        story_id = kwargs.get(self.lookup_field)
        if should_count_view("story", story_id, get_client_ip(request)):
            increment_story_view_count.delay(story_id)
        return response


class StorySimilarView(ListAPIView):
    """Stories ranked by embedding similarity (L2Distance) to a given story."""

    serializer_class = StoryListSerializer
    pagination_class = SimilarCursorPagination
    permission_classes = [IsAuthenticatedOrReadOnly]

    @extend_schema(
        summary="Get similar stories",
        description=(
            "Retrieve stories similar to the specified story based on embedding "
            "similarity using L2Distance. Only returns stories that have embeddings."
        ),
        responses={
            200: StoryListSerializer(many=True),
            404: OpenApiResponse(description="Invalid cursor"),
        },
    )
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)

    def get_queryset(self):
        story_id = self.kwargs.get("story_id")
        # None when the story is missing or has no embedding yet.
        embedding = (
            Story.objects.filter(story_id=story_id)
            .values_list("embedding", flat=True)
            .first()
        )
        if embedding is None:
            return Story.objects.none()

        users = _annotated_users().defer(*LIST_USER_DEFERRED)
        distance = L2Distance(
            Cast("embedding", HalfVectorField(dimensions=1536)),
            embedding,
        )
        return (
            Story.objects.filter(embedding__isnull=False)
            .exclude(story_id=story_id)
            .only(*STORY_FIELDS)
            .prefetch_related(Prefetch("user", queryset=users))
            .order_by(distance, "story_id")
        )

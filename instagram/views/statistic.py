import hashlib

from django.core.cache import cache
from django.core.files.storage import default_storage
from django.db.models import Exists
from django.db.models import OuterRef
from django.db.models import Prefetch
from django.db.models import Value
from rest_framework.permissions import AllowAny
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from instagram.constants import LIST_USER_DEFERRED
from instagram.constants import STORY_FIELDS
from instagram.models import Post
from instagram.models import Story
from instagram.models.user import User as InstagramUser
from instagram.schemas import statistic_schema
from instagram.serializers.posts import PostListSerializer
from instagram.serializers.stories import StoryListSerializer

CACHE_KEY = "instagram_statistic_v2"
CACHE_TTL = 60 * 30  # 30 minutes
POPULAR_LIMIT = 20


def _get_cache_key(request):
    """Return a shared key for absolute storage URLs, or scope by origin."""
    if default_storage.url("probe").startswith(("http://", "https://")):
        return CACHE_KEY
    origin = f"{request.scheme}://{request.get_host().lower()}"
    md5_hash = hashlib.md5(origin.encode(), usedforsecurity=False).hexdigest()
    return f"{CACHE_KEY}_{md5_hash}"


def _get_popular_stories():
    """Return the most viewed stories with lean user prefetching."""
    users = InstagramUser.objects.annotate(
        has_stories=Value(value=True),
        has_history=Exists(
            InstagramUser.history.model.objects.filter(uuid=OuterRef("pk")),
        ),
    ).defer(*LIST_USER_DEFERRED)
    return (
        Story.objects.only(*STORY_FIELDS)
        .prefetch_related(Prefetch("user", queryset=users))
        .order_by("-view_count", "-created_at", "-pk")[:POPULAR_LIMIT]
    )


class InstagramStatisticView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    @statistic_schema
    def get(self, request: Request) -> Response:
        cache_key = _get_cache_key(request)
        cached = cache.get(cache_key)
        if cached is not None:
            return Response(cached)

        total_users = InstagramUser.objects.count()
        total_stories = Story.objects.count()
        total_posts = Post.objects.count()

        popular_stories = (
            StoryListSerializer(
                _get_popular_stories(),
                many=True,
                context={"request": request},
            ).data
            if total_stories > 0
            else []
        )
        popular_posts = (
            PostListSerializer(
                Post.list_queryset().order_by("-view_count", "-post_created_at", "-pk")[
                    :POPULAR_LIMIT
                ],
                many=True,
                context={"request": request},
            ).data
            if total_posts > 0
            else []
        )

        data = {
            "total_users": total_users,
            "total_stories": total_stories,
            "total_posts": total_posts,
            "popular_stories": popular_stories,
            "popular_posts": popular_posts,
        }
        cache.set(cache_key, data, CACHE_TTL)
        return Response(data)

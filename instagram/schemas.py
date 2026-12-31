from drf_spectacular.utils import OpenApiResponse
from drf_spectacular.utils import extend_schema
from drf_spectacular.utils import inline_serializer
from rest_framework import serializers

from instagram.serializers.posts import CreatePostSerializer
from instagram.serializers.posts import PostListSerializer
from instagram.serializers.stories import CreateStorySerializer
from instagram.serializers.stories import StoryListSerializer

post_archive_schema = extend_schema(
    summary="Archive an Instagram post",
    description=(
        "Queue an Instagram post or reel for archiving, by URL via SaveAPI or "
        "from a raw payload (image, video, reel, or carousel). The post is "
        "saved in the background, so the response holds the id and status of "
        "the archive request, not the post."
    ),
    request=CreatePostSerializer,
    responses={
        202: OpenApiResponse(
            response=inline_serializer(
                name="PostArchiveAccepted",
                fields={
                    "id": serializers.IntegerField(),
                    "status": serializers.CharField(),
                },
            ),
            description="Archive request queued",
        ),
        400: OpenApiResponse(
            description="Invalid request payload or Instagram post URL",
        ),
        403: OpenApiResponse(description="Authentication required"),
        429: OpenApiResponse(description="Daily archive limit reached"),
        503: OpenApiResponse(description="Archive queue unavailable"),
    },
)


story_archive_schema = extend_schema(
    summary="Archive an Instagram story",
    description=(
        "Queue one Instagram story from a raw extension payload for archiving. "
        "The story is saved in the background, so the response holds the id "
        "and status of the archive request, not the story."
    ),
    request=CreateStorySerializer,
    responses={
        202: OpenApiResponse(
            response=inline_serializer(
                name="StoryArchiveAccepted",
                fields={
                    "id": serializers.IntegerField(),
                    "status": serializers.CharField(),
                },
            ),
            description="Archive request queued",
        ),
        400: OpenApiResponse(description="Invalid request payload"),
        403: OpenApiResponse(description="Authentication required"),
        429: OpenApiResponse(description="Daily archive limit reached"),
        503: OpenApiResponse(description="Archive queue unavailable"),
    },
)


statistic_schema = extend_schema(
    summary="Get archive statistics and popular content",
    description=(
        "Return archive totals along with the 20 most viewed stories and posts. "
        "Results are cached for 30 minutes and never include view counts."
    ),
    responses={
        200: OpenApiResponse(
            response=inline_serializer(
                name="InstagramStatistic",
                fields={
                    "total_users": serializers.IntegerField(),
                    "total_stories": serializers.IntegerField(),
                    "total_posts": serializers.IntegerField(),
                    "popular_stories": StoryListSerializer(many=True),
                    "popular_posts": PostListSerializer(many=True),
                },
            ),
            description="Archive totals and popular stories and posts",
        ),
    },
)

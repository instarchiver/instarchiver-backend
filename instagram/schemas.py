from drf_spectacular.utils import OpenApiResponse
from drf_spectacular.utils import extend_schema
from drf_spectacular.utils import inline_serializer
from rest_framework import serializers

from instagram.serializers.posts import CreatePostSerializer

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

from drf_spectacular.utils import OpenApiResponse
from drf_spectacular.utils import extend_schema
from drf_spectacular.utils import inline_serializer
from rest_framework import serializers

from instagram.serializers.posts import CreatePostSerializer
from instagram.serializers.posts import PostDetailSerializer

post_archive_schema = extend_schema(
    summary="Archive an Instagram post",
    description=(
        "Archive an Instagram post or reel by URL via SaveAPI, or submit a raw "
        "post payload to save its owner. Returns 201 when newly archived, 200 "
        "if already saved, or 202 when saving the owner from a raw payload."
    ),
    request=CreatePostSerializer,
    responses={
        200: PostDetailSerializer,
        201: PostDetailSerializer,
        202: OpenApiResponse(
            response=inline_serializer(
                name="PostArchiveRawAcceptedResponse",
                fields={
                    "detail": serializers.CharField(),
                    "owner": inline_serializer(
                        name="PostArchiveRawOwnerSummary",
                        fields={
                            "uuid": serializers.UUIDField(),
                            "username": serializers.CharField(),
                            "created": serializers.BooleanField(),
                        },
                    ),
                },
            ),
            description="Owner saved from raw payload",
        ),
        400: OpenApiResponse(
            description="Invalid request payload or Instagram post URL",
        ),
        403: OpenApiResponse(description="Authentication required"),
        404: OpenApiResponse(description="Instagram post not found or private"),
        429: OpenApiResponse(
            description="Daily archive limit or upstream rate limit",
        ),
        502: OpenApiResponse(description="Upstream service error"),
        503: OpenApiResponse(description="Post archiving service not configured"),
        504: OpenApiResponse(description="Upstream service timed out"),
    },
)

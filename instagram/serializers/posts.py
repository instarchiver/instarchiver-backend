from rest_framework import serializers

from instagram.models import Post
from instagram.models import PostMedia
from instagram.serializers.users import InstagramUserDetailSerializer
from instagram.serializers.users import InstagramUserListSerializer
from instagram.utils import normalize_instagram_post_url


class PostArchiveRawOwnerSerializer(serializers.Serializer):
    """Serializer for the owner object inside a raw Instagram post payload."""

    id = serializers.CharField(
        max_length=50,
        required=False,
        allow_null=True,
        allow_blank=True,
    )
    username = serializers.CharField(max_length=150)
    fullName = serializers.CharField(  # noqa: N815
        required=False,
        allow_null=True,
        allow_blank=True,
        default="",
    )
    isPrivate = serializers.BooleanField(  # noqa: N815
        required=False,
        allow_null=True,
        default=False,
    )
    isVerified = serializers.BooleanField(  # noqa: N815
        required=False,
        allow_null=True,
        default=False,
    )
    profilePicUrl = serializers.CharField(  # noqa: N815
        required=False,
        allow_null=True,
        allow_blank=True,
        default="",
    )


class CreatePostSerializer(serializers.Serializer):
    """Serializer for creating or archiving an Instagram post from a URL or raw data."""

    url = serializers.URLField(
        max_length=2048,
        required=False,
        allow_null=True,
        allow_blank=True,
        help_text="Instagram post, reel, or share URL to archive.",
    )
    raw = serializers.DictField(
        required=False,
        allow_null=True,
        help_text="Raw Instagram post payload.",
    )

    def validate_url(self, value):
        """Validate and normalize the Instagram post URL.

        Args:
            value (str or None): Instagram post, reel, or share URL, or blank/None.

        Returns:
            str or None: Canonical Instagram URL, or None when blank or omitted.
        """
        if value is None or not value.strip():
            return None
        try:
            canonical_url, _ = normalize_instagram_post_url(value)
        except ValueError as exc:
            raise serializers.ValidationError(str(exc)) from exc
        return canonical_url

    def validate_raw(self, value):
        """Validate that raw includes a valid owner object.

        Args:
            value (dict or None): Raw Instagram post payload.

        Returns:
            dict or None: Raw payload with validated owner data, or None.
        """
        if value is None:
            return None
        owner = value.get("owner")
        if not isinstance(owner, dict):
            msg = "This field is required."
            raise serializers.ValidationError({"owner": [msg]})
        owner_serializer = PostArchiveRawOwnerSerializer(data=owner)
        if not owner_serializer.is_valid():
            raise serializers.ValidationError({"owner": owner_serializer.errors})
        return {**value, "owner": owner_serializer.validated_data}

    def validate(self, attrs):
        """Require at least one of url or raw.

        Args:
            attrs (dict): Validated serializer fields.

        Returns:
            dict: Validated payload containing at least url or raw.
        """
        if not attrs.get("url") and attrs.get("raw") is None:
            msg = "Provide at least one of url or raw."
            raise serializers.ValidationError(msg)
        return attrs


class PostMediaSerializer(serializers.ModelSerializer):
    class Meta:
        model = PostMedia
        fields = [
            "id",
            "thumbnail_url",
            "blur_data_url",
            "media_url",
            "thumbnail",
            "media",
            "width",
            "height",
            "created_at",
            "updated_at",
        ]


class PostListSerializer(serializers.ModelSerializer):
    user = InstagramUserListSerializer(read_only=True)
    media_count = serializers.SerializerMethodField()
    media = PostMediaSerializer(source="postmedia_set", many=True, read_only=True)

    class Meta:
        model = Post
        fields = [
            "id",
            "variant",
            "thumbnail_url",
            "thumbnail",
            "blur_data_url",
            "width",
            "height",
            "caption",
            "media_count",
            "is_flagged",
            "post_created_at",
            "created_at",
            "updated_at",
            "media",
            "user",
        ]

    def get_media_count(self, obj):
        """Return the number of media items, counted from the prefetched rows."""
        return len(obj.postmedia_set.all())


class PostDetailSerializer(serializers.ModelSerializer):
    user = InstagramUserDetailSerializer(read_only=True)
    media = PostMediaSerializer(source="postmedia_set", many=True, read_only=True)

    class Meta:
        model = Post
        fields = [
            "id",
            "variant",
            "thumbnail_url",
            "thumbnail",
            "blur_data_url",
            "caption",
            "width",
            "height",
            "is_flagged",
            "post_created_at",
            "created_at",
            "updated_at",
            "media",
            "user",
        ]

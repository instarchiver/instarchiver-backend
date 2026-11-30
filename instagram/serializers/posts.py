import json

from rest_framework import serializers

from instagram.models import Post
from instagram.models import PostMedia
from instagram.serializers.users import InstagramUserDetailSerializer
from instagram.serializers.users import InstagramUserListSerializer
from instagram.utils import normalize_instagram_post_url

MAX_RAW_PAYLOAD_BYTES = 512 * 1024


class PostArchiveSerializer(serializers.Serializer):
    """Serializer for archiving an Instagram post from a URL or raw payload."""

    url = serializers.URLField(
        max_length=2048,
        required=False,
        allow_null=True,
        allow_blank=True,
        help_text="Instagram post, reel, or share URL to archive.",
    )
    raw = serializers.JSONField(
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
        """Validate the optional raw Instagram post payload.

        Args:
            value (dict, list, str, or None): Raw Instagram post payload.

        Returns:
            dict, list, str, or None: Validated non-empty payload, or None when empty.
        """
        if value is None:
            return None
        if not isinstance(value, dict | list | str):
            msg = "raw must be a JSON object, array, or string."
            raise serializers.ValidationError(msg)
        if isinstance(value, str):
            if not value.strip():
                return None
        elif not value:
            return None
        if len(json.dumps(value).encode("utf-8")) > MAX_RAW_PAYLOAD_BYTES:
            msg = f"raw payload exceeds the {MAX_RAW_PAYLOAD_BYTES} byte limit."
            raise serializers.ValidationError(msg)
        return value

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

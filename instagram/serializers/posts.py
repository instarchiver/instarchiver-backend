from rest_framework import serializers

from instagram.constants import INSTAGRAM_USERNAME_RE
from instagram.constants import MAX_MEDIA_URL_LENGTH
from instagram.constants import MAX_PG_INT
from instagram.constants import MAX_POST_ID_LENGTH
from instagram.constants import MAX_RAW_MEDIA_ITEMS
from instagram.constants import RESERVED_INSTAGRAM_SEGMENTS
from instagram.constants import SUPPORTED_RAW_MEDIA_TYPES
from instagram.models import Post
from instagram.models import PostMedia
from instagram.serializers.mixins import PrivateContentMixin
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

    def validate_username(self, value):
        """Ensure the owner username matches Instagram username rules."""
        if (
            not INSTAGRAM_USERNAME_RE.fullmatch(value)
            or value.lower() in RESERVED_INSTAGRAM_SEGMENTS
        ):
            msg = "Enter a valid Instagram username."
            raise serializers.ValidationError(msg)
        return value


class PostArchiveRawMediaSerializer(serializers.Serializer):
    """Serializer for a media item inside a raw Instagram post payload."""

    index = serializers.IntegerField(
        min_value=0,
        max_value=MAX_PG_INT,
        required=False,
        allow_null=True,
    )
    mediaType = serializers.ChoiceField(  # noqa: N815
        choices=["image", "video", "unknown"],
        required=False,
        allow_null=True,
    )
    width = serializers.IntegerField(
        max_value=MAX_PG_INT,
        required=False,
        allow_null=True,
    )
    height = serializers.IntegerField(
        max_value=MAX_PG_INT,
        required=False,
        allow_null=True,
    )
    imageUrl = serializers.CharField(  # noqa: N815
        max_length=MAX_MEDIA_URL_LENGTH,
        allow_null=True,
        allow_blank=True,
        default="",
    )
    videoUrl = serializers.CharField(  # noqa: N815
        max_length=MAX_MEDIA_URL_LENGTH,
        allow_null=True,
        allow_blank=True,
        default="",
    )

    def validate(self, attrs):
        """Ensure each media item resolves cleanly to image or video with a URL.

        Args:
            attrs (dict): Validated field values for a single media item.

        Returns:
            dict: Validated item with normalized mediaType, imageUrl, and videoUrl.
        """
        image_url = attrs.get("imageUrl") or ""
        video_url = attrs.get("videoUrl") or ""
        media_type = attrs.get("mediaType")

        if media_type in (None, "unknown"):
            if video_url:
                media_type = "video"
            elif image_url:
                media_type = "image"
            else:
                msg = "Provide imageUrl or videoUrl."
                raise serializers.ValidationError({"imageUrl": [msg]})

        if media_type == "image" and not image_url:
            msg = "This field is required."
            raise serializers.ValidationError({"imageUrl": [msg]})

        if media_type == "video" and not video_url:
            msg = "This field is required."
            raise serializers.ValidationError({"videoUrl": [msg]})

        attrs["mediaType"] = media_type
        attrs["imageUrl"] = image_url
        attrs["videoUrl"] = video_url
        return attrs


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

    @staticmethod
    def _validate_raw_pk(pk):
        """Normalize and validate an Instagram post pk or <pk>_<user_id> string.

        Args:
            pk (str or int or None): Raw pk value from the payload.

        Returns:
            str: Validated numeric post pk string.
        """
        cleaned_pk = (
            ""
            if isinstance(pk, bool) or not isinstance(pk, str | int)
            else str(pk).strip()
        )
        if "_" in cleaned_pk:
            head, _, tail = cleaned_pk.partition("_")
            if (
                head
                and tail
                and head.isascii()
                and head.isdigit()
                and tail.isascii()
                and tail.isdigit()
            ):
                cleaned_pk = head

        if (
            not cleaned_pk
            or len(cleaned_pk) > MAX_POST_ID_LENGTH
            or not (cleaned_pk.isascii() and cleaned_pk.isdigit())
        ):
            msg = "Enter a valid numeric post pk."
            raise serializers.ValidationError({"pk": [msg]})

        return cleaned_pk

    @staticmethod
    def _prepare_raw_media(media_type, media):
        """Validate post mediaType and media list shape before child validation.

        Args:
            media_type (Any): Post-level mediaType from the raw payload.
            media (Any): List of raw media item dicts.

        Returns:
            list: Media item dicts ready for PostArchiveRawMediaSerializer.
        """
        if media_type not in SUPPORTED_RAW_MEDIA_TYPES:
            msg = "Unsupported mediaType."
            raise serializers.ValidationError({"mediaType": [msg]})

        if (
            not isinstance(media, list)
            or not media
            or not all(isinstance(item, dict) for item in media)
        ):
            msg = "Provide at least one media item."
            raise serializers.ValidationError({"media": [msg]})

        if len(media) > MAX_RAW_MEDIA_ITEMS:
            msg = f"At most {MAX_RAW_MEDIA_ITEMS} media items are allowed."
            raise serializers.ValidationError({"media": [msg]})

        if media_type in ("image", "video"):
            if len(media) != 1:
                msg = f"Single-{media_type} posts must contain exactly one media item."
                raise serializers.ValidationError({"media": [msg]})
            first = media[0]
            if first.get("mediaType") in (None, "unknown"):
                return [{**first, "mediaType": media_type}]
            return media

        return media

    @staticmethod
    def _validate_raw_media(media_type, media):
        """Validate raw media items and resolve the normalized post mediaType.

        Args:
            media_type (Any): Post-level mediaType from the raw payload.
            media (Any): List of raw media item dicts.

        Returns:
            tuple: (resolved_media_type, merged_media) for persistence.
        """
        prepared = CreatePostSerializer._prepare_raw_media(media_type, media)
        media_serializer = PostArchiveRawMediaSerializer(data=prepared, many=True)
        if not media_serializer.is_valid():
            raise serializers.ValidationError({"media": media_serializer.errors})

        validated_media = media_serializer.validated_data
        if media_type in ("image", "video") and (
            validated_media[0]["mediaType"] != media_type
        ):
            msg = f"Media item type must match post mediaType '{media_type}'."
            raise serializers.ValidationError({"media": [msg]})

        if media_type == "unknown":
            resolved_media_type = (
                "carousel"
                if len(validated_media) > 1
                else validated_media[0]["mediaType"]
            )
        else:
            resolved_media_type = media_type

        merged_media = [
            {**orig, **validated}
            for orig, validated in zip(media, validated_media, strict=True)
        ]
        return resolved_media_type, merged_media

    def validate_raw(self, value):
        """Validate that raw includes owner, pk, and supported media items.

        Args:
            value (dict or None): Raw Instagram post payload.

        Returns:
            dict or None: Raw payload with validated owner and media, or None.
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

        cleaned_pk = self._validate_raw_pk(value.get("pk"))
        resolved_media_type, merged_media = self._validate_raw_media(
            value.get("mediaType"),
            value.get("media"),
        )

        return {
            **value,
            "pk": cleaned_pk,
            "mediaType": resolved_media_type,
            "owner": owner_serializer.validated_data,
            "media": merged_media,
        }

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


class PostListSerializer(PrivateContentMixin, serializers.ModelSerializer):
    locked_fields = ("thumbnail", "thumbnail_url")
    locked_nested = "media"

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


class PostDetailSerializer(PrivateContentMixin, serializers.ModelSerializer):
    locked_fields = ("thumbnail", "thumbnail_url")
    locked_nested = "media"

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

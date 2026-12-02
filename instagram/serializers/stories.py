from rest_framework import serializers

from instagram.constants import INSTAGRAM_USERNAME_RE
from instagram.models import Story
from instagram.serializers.posts import CreatePostSerializer
from instagram.serializers.posts import PostArchiveRawOwnerSerializer
from instagram.serializers.users import InstagramUserDetailSerializer
from instagram.serializers.users import InstagramUserListSerializer


class StoryListSerializer(serializers.ModelSerializer):
    user = InstagramUserListSerializer(read_only=True)

    class Meta:
        model = Story
        fields = [
            "story_id",
            "user",
            "thumbnail",
            "blur_data_url",
            "media",
            "is_flagged",
            "created_at",
            "story_created_at",
        ]


class StoryDetailSerializer(StoryListSerializer):
    user = InstagramUserDetailSerializer(read_only=True)  # type: ignore[assignment]


class CreateStorySerializer(serializers.Serializer):
    """Serializer for archiving one Instagram story from a raw extension payload."""

    raw = serializers.DictField(help_text="Raw Instagram story payload.")

    def validate_raw(self, value):
        """Validate the owner, pk and single media item of a raw story payload.

        Args:
            value (dict): Raw Instagram story payload.

        Returns:
            dict: Raw payload with validated pk, owner, mediaType and media.
        """
        if value.get("productType") != "story":
            msg = "Only story payloads are supported."
            raise serializers.ValidationError({"productType": [msg]})

        if not isinstance(value.get("url"), str | None):
            raise serializers.ValidationError({"url": ["Must be a string."]})

        owner = value.get("owner")
        if not isinstance(owner, dict):
            msg = "This field is required."
            raise serializers.ValidationError({"owner": [msg]})
        owner_serializer = PostArchiveRawOwnerSerializer(data=owner)
        if not owner_serializer.is_valid():
            raise serializers.ValidationError({"owner": owner_serializer.errors})
        owner_data = owner_serializer.validated_data
        if not INSTAGRAM_USERNAME_RE.fullmatch(owner_data["username"].strip()):
            msg = "Enter a valid Instagram username."
            raise serializers.ValidationError({"owner": {"username": [msg]}})

        pk = CreatePostSerializer._validate_raw_pk(value.get("pk"))  # noqa: SLF001

        media_type = value.get("mediaType")
        if media_type not in ("image", "video"):
            msg = "Stories must be an image or a video."
            raise serializers.ValidationError({"mediaType": [msg]})
        _, media = CreatePostSerializer._validate_raw_media(  # noqa: SLF001
            media_type,
            value.get("media"),
        )

        return {
            **value,
            "pk": pk,
            "mediaType": media_type,
            "owner": owner_data,
            "media": media,
        }

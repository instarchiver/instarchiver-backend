from unittest.mock import patch

from django.test import TestCase

from instagram.serializers.posts import CreatePostSerializer
from instagram.serializers.posts import PostArchiveRawOwnerSerializer
from instagram.serializers.users import CreateInstagramUserStoryCreditSerializer
from instagram.serializers.users import InstagramUserCreateSerializer
from instagram.serializers.users import InstagramUserHistoryListSerializer
from instagram.tests.factories import InstagramUserFactory


class TestInstagramUserCreateSerializer(TestCase):
    """Tests for the InstagramUserCreateSerializer."""

    def test_validate_username_raises_if_already_exists(self):
        """Test that validate_username raises ValidationError for duplicate username."""
        InstagramUserFactory(username="existinguser")
        serializer = InstagramUserCreateSerializer(data={"username": "existinguser"})
        assert not serializer.is_valid()
        assert "username" in serializer.errors

    def test_validate_username_passes_for_new_username(self):
        """Test that validate_username passes for a brand-new username."""
        serializer = InstagramUserCreateSerializer(data={"username": "brandnewuser"})
        # is_valid() calls validate_username; data is valid at this stage
        assert serializer.is_valid()

    @patch("instagram.serializers.users.InstagramUser.update_profile_from_api")
    def test_create_calls_update_profile_from_api(self, mock_update):
        """Test that create() calls update_profile_from_api on the new user."""
        serializer = InstagramUserCreateSerializer(data={"username": "newuser123"})
        assert serializer.is_valid()
        serializer.save()
        mock_update.assert_called_once()


class TestInstagramUserHistoryListSerializer(TestCase):
    """Tests for the InstagramUserHistoryListSerializer.get_profile_picture."""

    def test_get_profile_picture_returns_none_when_empty(self):
        """Test that get_profile_picture returns None when no profile picture."""
        user = InstagramUserFactory(original_profile_picture_url="")
        # Access the history record
        history_record = user.history.first()
        serializer = InstagramUserHistoryListSerializer(history_record)
        assert serializer.data["profile_picture"] is None

    @patch("instagram.serializers.users.default_storage")
    def test_get_profile_picture_returns_url_when_set(self, mock_storage):
        """Test that get_profile_picture returns a URL when profile picture is set."""
        mock_storage.url.return_value = "https://example.com/storage/pic.jpg"
        user = InstagramUserFactory(original_profile_picture_url="")
        history_record = user.history.first()
        # Manually set the profile_picture on the history object to simulate a saved pic
        history_record.profile_picture = "users/testuser/pic.jpg"
        serializer = InstagramUserHistoryListSerializer(history_record)
        assert (
            serializer.data["profile_picture"] == "https://example.com/storage/pic.jpg"
        )
        mock_storage.url.assert_called_once_with("users/testuser/pic.jpg")


class TestCreateInstagramUserStoryCreditSerializer(TestCase):
    """Tests for the CreateInstagramUserStoryCreditSerializer."""

    def test_valid_positive_credit(self):
        """Test that a valid positive credit value passes validation."""
        serializer = CreateInstagramUserStoryCreditSerializer(data={"story_credit": 10})
        assert serializer.is_valid()
        assert serializer.validated_data["story_credit"] == 10  # noqa: PLR2004

    def test_zero_credit_is_valid(self):
        """Test that zero credit value is valid."""
        serializer = CreateInstagramUserStoryCreditSerializer(data={"story_credit": 0})
        assert serializer.is_valid()

    def test_negative_credit_raises_validation_error(self):
        """Test that a negative credit value fails validation."""
        serializer = CreateInstagramUserStoryCreditSerializer(
            data={"story_credit": -5},
        )
        assert not serializer.is_valid()
        assert "story_credit" in serializer.errors


class TestPostArchiveRawOwnerSerializer(TestCase):
    """Tests for PostArchiveRawOwnerSerializer."""

    def test_requires_username(self):
        serializer = PostArchiveRawOwnerSerializer(data={"id": "123"})
        assert not serializer.is_valid()
        assert "username" in serializer.errors

    def test_valid_with_sample_owner(self):
        serializer = PostArchiveRawOwnerSerializer(
            data={
                "id": "59555261982",
                "username": "wo.ai.ni.media",
                "fullName": "AI NEWS UPDATES TRENDS INSIGHT",
                "isPrivate": False,
                "isVerified": False,
                "profilePicUrl": "https://instagram.fdps8-1.fna.fbcdn.net/pic.jpg",
            },
        )
        assert serializer.is_valid(), serializer.errors

    def test_accepts_leading_and_trailing_underscores(self):
        for username in ("sofia1801_", "_sofia"):
            serializer = PostArchiveRawOwnerSerializer(
                data={"id": "123", "username": username},
            )
            assert serializer.is_valid(), (username, serializer.errors)

    def test_rejects_invalid_or_reserved_usernames(self):
        for username in (
            "_.._",
            "../../evil",
            "stories",
            ".alice",
            "alice.",
            "a" * 31,
        ):
            serializer = PostArchiveRawOwnerSerializer(
                data={"id": "123", "username": username},
            )
            assert not serializer.is_valid(), username
            assert "username" in serializer.errors


class TestCreatePostSerializer(TestCase):
    """Tests for CreatePostSerializer."""

    def _valid_raw(self):
        return {
            "source": "api_v1_media_info",
            "pk": "4035036114023448895",
            "mediaType": "image",
            "owner": {"id": "123", "username": "alice"},
            "media": [
                {
                    "index": 0,
                    "id": "4035036114023448895_123",
                    "mediaType": "image",
                    "width": 3072,
                    "height": 4096,
                    "imageUrl": "https://instagram.fdps8-1.fna.fbcdn.net/photo.jpg",
                },
            ],
        }

    def test_valid_with_url_only(self):
        serializer = CreatePostSerializer(
            data={"url": "https://www.instagram.com/p/C_abc123/?utm_source=ig"},
        )
        assert serializer.is_valid(), serializer.errors
        assert (
            serializer.validated_data["url"] == "https://www.instagram.com/p/C_abc123/"
        )

    def test_valid_with_raw_only_preserves_extra_keys(self):
        serializer = CreatePostSerializer(data={"raw": self._valid_raw()})
        assert serializer.is_valid(), serializer.errors
        raw = serializer.validated_data["raw"]
        assert raw["source"] == "api_v1_media_info"
        assert raw["pk"] == "4035036114023448895"
        assert raw["owner"]["username"] == "alice"
        assert raw["media"][0]["id"] == "4035036114023448895_123"
        assert (
            raw["media"][0]["imageUrl"]
            == "https://instagram.fdps8-1.fna.fbcdn.net/photo.jpg"
        )

    def test_valid_with_both_url_and_raw(self):
        serializer = CreatePostSerializer(
            data={
                "url": "https://www.instagram.com/p/C_abc123/",
                "raw": self._valid_raw(),
            },
        )
        assert serializer.is_valid(), serializer.errors
        assert (
            serializer.validated_data["url"] == "https://www.instagram.com/p/C_abc123/"
        )
        assert serializer.validated_data["raw"]["owner"]["username"] == "alice"

    def test_invalid_when_neither_url_nor_raw_is_provided(self):
        for data in ({}, {"url": None, "raw": None}, {"url": "", "raw": None}):
            serializer = CreatePostSerializer(data=data)
            assert not serializer.is_valid()
            assert "non_field_errors" in serializer.errors

    def test_invalid_when_raw_is_missing_owner_or_owner_username(self):
        for bad_raw in ({}, {"id": "123"}):
            serializer = CreatePostSerializer(data={"raw": bad_raw})
            assert not serializer.is_valid()
            assert "owner" in serializer.errors["raw"]

        missing_username = CreatePostSerializer(
            data={"raw": {"owner": {"id": "123"}}},
        )
        assert not missing_username.is_valid()
        assert "username" in missing_username.errors["raw"]["owner"]

    def test_invalid_when_raw_pk_is_missing_or_malformed(self):
        for bad_pk in (None, "", True, "123/456", "ai-search", "123\x00456", "1" * 51):
            raw = self._valid_raw()
            raw["pk"] = bad_pk
            serializer = CreatePostSerializer(data={"raw": raw})
            assert not serializer.is_valid()
            assert "pk" in serializer.errors["raw"]

    def test_invalid_when_raw_media_type_is_unsupported(self):
        for media_type in (None, "story", "bogus", [], {}):
            raw = self._valid_raw()
            raw["mediaType"] = media_type
            serializer = CreatePostSerializer(data={"raw": raw})
            assert not serializer.is_valid()
            assert "mediaType" in serializer.errors["raw"]

    def test_invalid_when_raw_media_is_not_single_image_item(self):
        raw = self._valid_raw()
        for bad_media in ([], [raw["media"][0], raw["media"][0]], "bad"):
            candidate = {**raw, "media": bad_media}
            serializer = CreatePostSerializer(data={"raw": candidate})
            assert not serializer.is_valid()
            assert "media" in serializer.errors["raw"]

        missing_image_url = {
            **raw,
            "media": [{"index": 0, "mediaType": "image"}],
        }
        serializer = CreatePostSerializer(data={"raw": missing_image_url})
        assert not serializer.is_valid()
        assert "imageUrl" in serializer.errors["raw"]["media"][0]

    def test_valid_with_raw_video_with_and_without_cover(self):
        for product_type, cover in (
            ("clips", "https://cdn.example.com/c.jpg"),
            ("igtv", None),
        ):
            raw = {
                "source": "api_v1_media_info",
                "pk": "4028064564506286393",
                "mediaType": "video",
                "productType": product_type,
                "owner": {"id": "79648247182", "username": "spritecook.ai"},
                "media": [
                    {
                        "index": 0,
                        "mediaType": "video",
                        "width": 1080,
                        "height": 1920,
                        "imageUrl": cover,
                        "videoUrl": "https://instagram.fdps8-1.fna.fbcdn.net/v.mp4",
                    },
                ],
            }
            serializer = CreatePostSerializer(data={"raw": raw})
            assert serializer.is_valid(), serializer.errors
            validated_media = serializer.validated_data["raw"]["media"][0]
            assert validated_media["mediaType"] == "video"
            assert validated_media["imageUrl"] == (cover or "")
            assert (
                validated_media["videoUrl"]
                == "https://instagram.fdps8-1.fna.fbcdn.net/v.mp4"
            )

    def test_invalid_raw_video_cases(self):
        base_video = {
            "pk": "4028064564506286393",
            "mediaType": "video",
            "owner": {"id": "79648247182", "username": "spritecook.ai"},
            "media": [
                {
                    "index": 0,
                    "mediaType": "video",
                    "imageUrl": "https://instagram.fdps8-1.fna.fbcdn.net/cover.jpg",
                    "videoUrl": "https://instagram.fdps8-1.fna.fbcdn.net/v.mp4",
                },
            ],
        }
        for bad_video_url in (None, ""):
            raw = {
                **base_video,
                "media": [{**base_video["media"][0], "videoUrl": bad_video_url}],
            }
            serializer = CreatePostSerializer(data={"raw": raw})
            assert not serializer.is_valid()
            assert "videoUrl" in serializer.errors["raw"]["media"][0]

        multi_item = {
            **base_video,
            "media": [base_video["media"][0], base_video["media"][0]],
        }
        serializer = CreatePostSerializer(data={"raw": multi_item})
        assert not serializer.is_valid()
        assert "media" in serializer.errors["raw"]

        mismatched = {
            **base_video,
            "media": [
                {
                    "index": 0,
                    "mediaType": "image",
                    "imageUrl": "https://instagram.fdps8-1.fna.fbcdn.net/photo.jpg",
                },
            ],
        }
        serializer = CreatePostSerializer(data={"raw": mismatched})
        assert not serializer.is_valid()
        assert "media" in serializer.errors["raw"]

    def test_single_post_inherits_top_level_type_when_item_is_unknown(self):
        raw = {
            "pk": "4028064564506286393",
            "mediaType": "video",
            "owner": {"id": "123", "username": "alice"},
            "media": [
                {
                    "mediaType": "unknown",
                    "imageUrl": "https://instagram.fdps8-1.fna.fbcdn.net/cover.jpg",
                    "videoUrl": None,
                },
            ],
        }
        serializer = CreatePostSerializer(data={"raw": raw})
        assert not serializer.is_valid()
        assert "videoUrl" in serializer.errors["raw"]["media"][0]

    def test_valid_carousel_all_video_all_image_mixed_and_single_item(self):
        image_slide = {
            "index": 0,
            "mediaType": "image",
            "imageUrl": "https://instagram.fdps8-1.fna.fbcdn.net/photo.jpg",
        }
        video_slide = {
            "index": 1,
            "mediaType": "video",
            "imageUrl": "https://instagram.fdps8-1.fna.fbcdn.net/cover.jpg",
            "videoUrl": "https://instagram.fdps8-1.fna.fbcdn.net/clip.mp4",
        }
        cases = (
            [video_slide, {**video_slide, "index": 2}],
            [image_slide, {**image_slide, "index": 1}],
            [image_slide, video_slide],
            [image_slide],
        )
        for media in cases:
            raw = {
                "pk": "4038962894859887720",
                "mediaType": "carousel",
                "owner": {"id": "45374573700", "username": "openai"},
                "media": media,
            }
            serializer = CreatePostSerializer(data={"raw": raw})
            assert serializer.is_valid(), serializer.errors
            assert serializer.validated_data["raw"]["mediaType"] == "carousel"

    def test_invalid_carousel_cases_and_sparse_error_dict(self):
        valid_image = {
            "index": 0,
            "mediaType": "image",
            "imageUrl": "https://instagram.fdps8-1.fna.fbcdn.net/photo.jpg",
        }
        bad_slide_two = {
            "pk": "4038962894859887720",
            "mediaType": "carousel",
            "owner": {"id": "45374573700", "username": "openai"},
            "media": [
                valid_image,
                {
                    "index": 1,
                    "mediaType": "video",
                    "imageUrl": "https://instagram.fdps8-1.fna.fbcdn.net/cover.jpg",
                },
            ],
        }
        serializer = CreatePostSerializer(data={"raw": bad_slide_two})
        assert not serializer.is_valid()
        media_errors = serializer.errors["raw"]["media"]
        assert 0 not in media_errors
        assert "videoUrl" in media_errors[1]

        for bad_media in ([valid_image, "bad"], [], [valid_image] * 51):
            raw = {
                "pk": "4038962894859887720",
                "mediaType": "carousel",
                "owner": {"id": "45374573700", "username": "openai"},
                "media": bad_media,
            }
            res = CreatePostSerializer(data={"raw": raw})
            assert not res.is_valid()
            assert "media" in res.errors["raw"]

    def test_unknown_media_type_is_inferred_from_media_items(self):
        image_slide = {
            "mediaType": "unknown",
            "imageUrl": "https://instagram.fdps8-1.fna.fbcdn.net/photo.jpg",
        }
        video_slide = {
            "mediaType": "unknown",
            "imageUrl": None,
            "videoUrl": "https://instagram.fdps8-1.fna.fbcdn.net/clip.mp4",
        }

        for media, expected_type in (
            ([image_slide], "image"),
            ([video_slide], "video"),
            ([image_slide, video_slide], "carousel"),
        ):
            raw = {
                "pk": "4035036114023448895",
                "mediaType": "unknown",
                "owner": {"id": "123", "username": "alice"},
                "media": media,
            }
            serializer = CreatePostSerializer(data={"raw": raw})
            assert serializer.is_valid(), serializer.errors
            assert serializer.validated_data["raw"]["mediaType"] == expected_type

        empty_urls = {
            "pk": "4035036114023448895",
            "mediaType": "unknown",
            "owner": {"id": "123", "username": "alice"},
            "media": [{"mediaType": "unknown", "imageUrl": "", "videoUrl": ""}],
        }
        serializer = CreatePostSerializer(data={"raw": empty_urls})
        assert not serializer.is_valid()
        assert "imageUrl" in serializer.errors["raw"]["media"][0]

    def test_pk_with_user_suffix_normalizes_and_rejects_malformed_suffix(self):
        raw = self._valid_raw()
        raw["pk"] = "4035036114023448895_41593085177"
        serializer = CreatePostSerializer(data={"raw": raw})
        assert serializer.is_valid(), serializer.errors
        assert serializer.validated_data["raw"]["pk"] == "4035036114023448895"

        for bad_pk in ("123_abc", "123_456_789", "_123", "123_"):
            bad = {**raw, "pk": bad_pk}
            res = CreatePostSerializer(data={"raw": bad})
            assert not res.is_valid()
            assert "pk" in res.errors["raw"]

    def test_url_exceeding_max_media_url_length_fails(self):
        raw = self._valid_raw()
        too_long = "https://cdn.example.com/" + ("a" * 2500)
        raw["media"][0]["imageUrl"] = too_long
        serializer = CreatePostSerializer(data={"raw": raw})
        assert not serializer.is_valid()
        assert "imageUrl" in serializer.errors["raw"]["media"][0]

    def test_allows_null_index_and_media_type_on_media_item(self):
        raw = self._valid_raw()
        raw["media"][0]["index"] = None
        raw["media"][0]["mediaType"] = None
        serializer = CreatePostSerializer(data={"raw": raw})
        assert serializer.is_valid(), serializer.errors

    def test_blank_or_null_url_with_valid_raw_normalizes_url_to_none(self):
        for url in (None, "", "   "):
            serializer = CreatePostSerializer(
                data={"url": url, "raw": self._valid_raw()},
            )
            assert serializer.is_valid(), serializer.errors
            assert serializer.validated_data["url"] is None

    def test_valid_url_with_null_raw_keeps_raw_none(self):
        serializer = CreatePostSerializer(
            data={"url": "https://www.instagram.com/p/C_abc123/", "raw": None},
        )
        assert serializer.is_valid(), serializer.errors
        assert (
            serializer.validated_data["url"] == "https://www.instagram.com/p/C_abc123/"
        )
        assert serializer.validated_data["raw"] is None

    def test_invalid_url_with_valid_raw_rejects_url(self):
        serializer = CreatePostSerializer(
            data={
                "url": "https://evil.com/p/C_abc123/",
                "raw": self._valid_raw(),
            },
        )
        assert not serializer.is_valid()
        assert "url" in serializer.errors

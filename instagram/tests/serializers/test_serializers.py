from unittest.mock import patch

from django.test import TestCase

from instagram.serializers.posts import MAX_RAW_PAYLOAD_BYTES
from instagram.serializers.posts import PostArchiveSerializer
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


class TestPostArchiveSerializer(TestCase):
    """Tests for PostArchiveSerializer."""

    def test_valid_with_url_only(self):
        serializer = PostArchiveSerializer(
            data={"url": "https://www.instagram.com/p/C_abc123/?utm_source=ig"},
        )
        assert serializer.is_valid(), serializer.errors
        assert (
            serializer.validated_data["url"] == "https://www.instagram.com/p/C_abc123/"
        )

    def test_valid_with_raw_only_for_dict_list_and_string(self):
        for payload in ({"id": "123"}, [{"id": "123"}], '{"id": "123"}'):
            serializer = PostArchiveSerializer(data={"raw": payload})
            assert serializer.is_valid(), serializer.errors
            assert serializer.validated_data["raw"] == payload

    def test_valid_with_both_url_and_raw(self):
        serializer = PostArchiveSerializer(
            data={
                "url": "https://www.instagram.com/p/C_abc123/",
                "raw": {"id": "123"},
            },
        )
        assert serializer.is_valid(), serializer.errors
        assert (
            serializer.validated_data["url"] == "https://www.instagram.com/p/C_abc123/"
        )
        assert serializer.validated_data["raw"] == {"id": "123"}

    def test_invalid_when_neither_url_nor_raw_is_provided(self):
        for data in (
            {},
            {"url": None, "raw": None},
            {"url": "", "raw": ""},
            {"raw": {}},
            {"raw": []},
            {"raw": ""},
            {"raw": "   "},
        ):
            serializer = PostArchiveSerializer(data=data)
            assert not serializer.is_valid()
            assert "non_field_errors" in serializer.errors

    def test_blank_or_null_url_with_valid_raw_normalizes_url_to_none(self):
        for url in (None, "", "   "):
            serializer = PostArchiveSerializer(
                data={"url": url, "raw": {"id": "123"}},
            )
            assert serializer.is_valid(), serializer.errors
            assert serializer.validated_data["url"] is None
            assert serializer.validated_data["raw"] == {"id": "123"}

    def test_valid_url_with_empty_raw_normalizes_raw_to_none(self):
        for empty_raw in (None, {}, [], "", "   "):
            serializer = PostArchiveSerializer(
                data={
                    "url": "https://www.instagram.com/p/C_abc123/",
                    "raw": empty_raw,
                },
            )
            assert serializer.is_valid(), serializer.errors
            assert (
                serializer.validated_data["url"]
                == "https://www.instagram.com/p/C_abc123/"
            )
            assert serializer.validated_data["raw"] is None

    def test_invalid_when_raw_is_scalar(self):
        for scalar in (True, False, 0, 1, 3.14):
            serializer = PostArchiveSerializer(data={"raw": scalar})
            assert not serializer.is_valid()
            assert "raw" in serializer.errors

    def test_invalid_when_raw_exceeds_byte_limit(self):
        oversized = {"blob": "a" * MAX_RAW_PAYLOAD_BYTES}
        serializer = PostArchiveSerializer(data={"raw": oversized})
        assert not serializer.is_valid()
        assert "raw" in serializer.errors

    def test_invalid_url_with_valid_raw_rejects_url(self):
        serializer = PostArchiveSerializer(
            data={
                "url": "https://evil.com/p/C_abc123/",
                "raw": {"id": "123"},
            },
        )
        assert not serializer.is_valid()
        assert "url" in serializer.errors

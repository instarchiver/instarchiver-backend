import base64
from datetime import UTC
from datetime import datetime
from io import BytesIO
from unittest.mock import patch

import pytest
import requests
from django.core.files.base import ContentFile
from django.core.files.storage import InMemoryStorage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from PIL import Image

from instagram.models import Post
from instagram.models import PostMedia
from instagram.tests.factories import InstagramUserFactory
from instagram.tests.factories import PostFactory
from instagram.tests.factories import PostMediaFactory
from instagram.tests.tasks.test_story_thumbnail import _make_video_bytes


class TestPostModel(TestCase):
    """Tests for the Post model methods."""

    def test_post_creation(self):
        """Test that a Post instance can be created successfully."""
        post = PostFactory()

        assert post.id is not None
        assert post.user is not None
        assert post.variant in [post.POST_VARIANT_NORMAL, post.POST_VARIANT_CAROUSEL]
        assert post.thumbnail_url is not None
        assert post.created_at is not None
        assert post.updated_at is not None

    def test_post_str_representation(self):
        """Test the string representation of a Post instance."""
        post = PostFactory()
        expected_str = f"{post.user.username} - {post.id}"

        assert str(post) == expected_str

    def test_post_user_relationship(self):
        """Test that Post has a valid relationship with User."""
        post = PostFactory()

        assert post.user.username is not None
        assert post.user.instagram_id is not None


class TestPostMediaModel(TestCase):
    """Tests for the PostMedia model."""

    def test_post_media_creation(self):
        """Test that a PostMedia instance can be created successfully."""
        post_media = PostMediaFactory()

        assert post_media.id is not None
        assert post_media.post is not None
        assert post_media.thumbnail_url is not None
        assert post_media.media_url is not None
        assert post_media.created_at is not None
        assert post_media.updated_at is not None

    def test_post_media_str_representation(self):
        """Test the string representation of a PostMedia instance."""
        post_media = PostMediaFactory()
        expected_str = f"{post_media.post.user.username} - {post_media.post.id}"

        assert str(post_media) == expected_str

    def test_post_media_post_relationship(self):
        """Test that PostMedia has a valid relationship with Post."""
        post_media = PostMediaFactory()

        assert post_media.post.id is not None
        assert post_media.post.user is not None
        assert post_media.post.variant is not None


class TestPostCaption(TestCase):
    """Tests for Post model caption field."""

    def test_post_caption_saved_from_factory(self):
        """Test that caption can be saved when creating a Post."""
        # Create post with caption
        caption_text = "This is a test caption for my post"
        post = PostFactory(caption=caption_text)

        # Verify caption was saved
        assert post.caption == caption_text

        # Verify it persists in database
        post.refresh_from_db()
        assert post.caption == caption_text

    def test_post_caption_accepts_empty_string(self):
        """Test that caption field accepts empty strings."""
        # Create post with empty caption
        post = PostFactory(caption="")

        # Verify empty caption was saved
        assert post.caption == ""

        # Verify it persists in database
        post.refresh_from_db()
        assert post.caption == ""

    def test_post_caption_accepts_long_text(self):
        """Test that caption field can handle long text."""
        # Create a long caption (Instagram allows up to 2,200 characters)
        long_caption = "A" * 2200

        # Create post with long caption
        post = PostFactory(caption=long_caption)

        # Verify long caption was saved
        assert post.caption == long_caption
        assert len(post.caption) == 2200  # noqa: PLR2004

        # Verify it persists in database
        post.refresh_from_db()
        assert post.caption == long_caption

    def test_post_caption_with_special_characters(self):
        """Test that caption field handles special characters and emojis."""
        # Create caption with special characters and emojis
        special_caption = "Hello! 👋 This is a #test with @mentions & emojis 🎉🔥"

        # Create post with special caption
        post = PostFactory(caption=special_caption)

        # Verify caption was saved correctly
        assert post.caption == special_caption

        # Verify it persists in database
        post.refresh_from_db()
        assert post.caption == special_caption

    def test_post_caption_with_newlines(self):
        """Test that caption field preserves newlines and formatting."""
        # Create caption with newlines
        multiline_caption = "Line 1\nLine 2\n\nLine 3 with double newline"

        # Create post with multiline caption
        post = PostFactory(caption=multiline_caption)

        # Verify caption preserves newlines
        assert post.caption == multiline_caption
        assert "\n" in post.caption

        # Verify it persists in database
        post.refresh_from_db()
        assert post.caption == multiline_caption

    def test_caption_extraction_from_raw_data(self):
        """Test caption is correctly extracted from raw_data during API update."""
        # Create a user
        user = InstagramUserFactory()

        # Create post with raw_data containing caption
        raw_data = {
            "pk": "1234567890",
            "display_uri": "https://example.com/image.jpg",
            "caption": {
                "text": "Caption from API",
            },
            "taken_at": 1234567890,
        }

        obj, _ = Post.objects.update_or_create(
            id=raw_data.get("pk"),
            user=user,
        )
        obj.raw_data = raw_data
        obj.thumbnail_url = raw_data.get("display_uri")
        obj.caption = (
            raw_data.get("caption").get("text") if raw_data.get("caption") else ""
        )
        obj.save()

        # Verify caption was extracted correctly
        post = Post.objects.get(id="1234567890")
        assert post.caption == "Caption from API"

    def test_caption_extraction_with_missing_caption(self):
        """Test caption extraction when caption is missing from raw_data."""
        # Create a user
        user = InstagramUserFactory()

        # Create post with raw_data without caption
        raw_data = {
            "pk": "9876543210",
            "display_uri": "https://example.com/image2.jpg",
            "taken_at": 1234567890,
        }

        obj, _ = Post.objects.update_or_create(
            id=raw_data.get("pk"),
            user=user,
        )
        obj.raw_data = raw_data
        obj.thumbnail_url = raw_data.get("display_uri")
        obj.caption = (
            raw_data.get("caption").get("text") if raw_data.get("caption") else ""
        )
        obj.save()

        # Verify caption defaults to empty string
        post = Post.objects.get(id="9876543210")
        assert post.caption == ""

    def test_caption_extraction_with_none_caption(self):
        """Test caption extraction when caption is None in raw_data."""
        # Create a user
        user = InstagramUserFactory()

        # Create post with raw_data with None caption
        raw_data = {
            "pk": "1111111111",
            "display_uri": "https://example.com/image3.jpg",
            "caption": None,
            "taken_at": 1234567890,
        }

        obj, _ = Post.objects.update_or_create(
            id=raw_data.get("pk"),
            user=user,
        )
        obj.raw_data = raw_data
        obj.thumbnail_url = raw_data.get("display_uri")
        obj.caption = (
            raw_data.get("caption").get("text") if raw_data.get("caption") else ""
        )
        obj.save()

        # Verify caption defaults to empty string
        post = Post.objects.get(id="1111111111")
        assert post.caption == ""


def _make_image_file():
    """Return a minimal SimpleUploadedFile that looks like a JPEG."""
    img = Image.new("RGB", (10, 10), color="red")
    buf = BytesIO()
    img.save(buf, format="JPEG")
    buf.seek(0)
    return SimpleUploadedFile("thumb.jpg", buf.read(), content_type="image/jpeg")


class TestPostDownloadThumbnail(TestCase):
    """Tests for the Post.download_thumbnail method."""

    def setUp(self):
        self.storage = InMemoryStorage()
        patcher = patch.object(
            Post._meta.get_field("thumbnail"),  # noqa: SLF001
            "storage",
            self.storage,
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    @patch("instagram.models.post.download_file_from_url")
    def test_downloads_and_saves_name(self, mock_download):
        """The file is stored and its name written to the row without history."""
        mock_download.return_value = (b"jpeg-bytes", "jpg")
        post = PostFactory(thumbnail_url="https://cdn.example.com/a.jpg")
        history_count = post.history.count()

        saved_name = post.download_thumbnail()

        assert saved_name.endswith(".jpg")
        assert Post.objects.get(pk=post.pk).thumbnail.name == saved_name
        assert post.history.count() == history_count
        mock_download.assert_called_once_with("https://cdn.example.com/a.jpg")

    @patch("instagram.models.post.download_file_from_url")
    def test_skips_without_url_or_on_failure(self, mock_download):
        """Nothing is saved when the URL is empty or the download fails."""
        post = PostFactory(thumbnail_url="")
        assert post.download_thumbnail() is None
        mock_download.assert_not_called()

        mock_download.return_value = (None, None)
        post.thumbnail_url = "https://cdn.example.com/a.jpg"
        assert post.download_thumbnail() is None
        assert not Post.objects.get(pk=post.pk).thumbnail

    @patch("instagram.models.post.download_file_from_url")
    def test_skips_when_thumbnail_exists(self, mock_download):
        """A post that already has a thumbnail is not downloaded again."""
        post = PostFactory()
        post.thumbnail.name = "posts/x/existing.jpg"

        assert post.download_thumbnail() is None
        mock_download.assert_not_called()

    @patch("instagram.models.post.download_file_from_url")
    def test_loser_of_race_deletes_its_file(self, mock_download):
        """If another worker saved a thumbnail first, the new file is removed."""
        mock_download.return_value = (b"jpeg-bytes", "jpg")
        post = PostFactory()
        Post.objects.filter(pk=post.pk).update(thumbnail="posts/x/winner.jpg")

        assert post.download_thumbnail() is None
        assert Post.objects.get(pk=post.pk).thumbnail.name == "posts/x/winner.jpg"
        _, files = self.storage.listdir(f"posts/{post.user.username}")
        assert files == []

    @patch("instagram.models.post.download_file_from_url")
    def test_video_is_stored_as_a_jpeg_frame(self, mock_download):
        """A video is stored as one JPEG frame, found by extension or header."""
        for extension in ("mp4", "bin"):
            mock_download.return_value = (_make_video_bytes(), extension)
            post = PostFactory(thumbnail_url="https://cdn.example.com/clip")

            saved_name = post.download_thumbnail()

            assert saved_name.endswith(".jpg")
            with self.storage.open(saved_name) as stored:
                assert Image.open(stored).format == "JPEG"

    @patch("instagram.models.post.download_file_from_url")
    def test_undecodable_video_saves_nothing(self, mock_download):
        """No thumbnail is stored when no frame can be cut."""
        mock_download.return_value = (b"not a video", "mp4")
        post = PostFactory()

        assert post.download_thumbnail() is None
        assert not Post.objects.get(pk=post.pk).thumbnail


class TestPostProcessThumbnail(TestCase):
    """Tests for the Post.process_thumbnail method."""

    def setUp(self):
        patcher = patch.object(
            Post._meta.get_field("thumbnail"),  # noqa: SLF001
            "storage",
            InMemoryStorage(),
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def _post_with_thumbnail(self, size=(200, 100), exif=None):
        buffer = BytesIO()
        Image.new("RGB", size, color="red").save(buffer, "JPEG", exif=exif or b"")
        post = PostFactory(blur_data_url="")
        post.thumbnail.save("thumb.jpg", ContentFile(buffer.getvalue()), save=False)
        Post.objects.filter(pk=post.pk).update(thumbnail=post.thumbnail.name)
        return post

    def test_saves_blur_and_size(self):
        """Blur, width and height are stored without a history row."""
        post = self._post_with_thumbnail()
        history_count = post.history.count()

        assert post.process_thumbnail() is True

        post.refresh_from_db()
        assert (post.width, post.height) == (200, 100)
        blur = Image.open(BytesIO(base64.b64decode(post.blur_data_url)))
        assert blur.format == "JPEG"
        assert post.history.count() == history_count

    def test_size_follows_exif_orientation(self):
        """A JPEG rotated by EXIF Orientation=6 is stored with the shown size."""
        exif = Image.Exif()
        exif[0x0112] = 6
        post = self._post_with_thumbnail(exif=exif.tobytes())

        post.process_thumbnail()

        post.refresh_from_db()
        assert (post.width, post.height) == (100, 200)

    def test_without_thumbnail_returns_false(self):
        """A post with no stored thumbnail is left alone."""
        post = PostFactory(blur_data_url="")

        assert post.process_thumbnail() is False
        post.refresh_from_db()
        assert post.blur_data_url == ""


class TestPostGenerateEmbedding(TestCase):
    """Tests for the Post.generate_embedding method."""

    def _post_with_thumbnail(self):
        post = PostFactory()
        Post.objects.filter(pk=post.pk).update(thumbnail="posts/x/a.jpg")
        post.refresh_from_db()
        return post

    def test_raises_without_thumbnail(self):
        """A post without a stored thumbnail cannot be embedded."""
        with pytest.raises(ValueError, match="Thumbnail file does not exist"):
            PostFactory().generate_embedding()

    @patch("instagram.models.post.generate_image_embedding")
    def test_saves_embedding_and_tokens(self, mock_embed):
        """The vector and token usage are stored without a history row."""
        mock_embed.return_value = ([0.1] * 1536, 42)
        post = self._post_with_thumbnail()
        history_count = post.history.count()

        assert len(post.generate_embedding()) == 1536  # noqa: PLR2004

        post.refresh_from_db()
        assert post.embedding_token_usage == 42  # noqa: PLR2004
        assert len(post.embedding) == 1536  # noqa: PLR2004
        assert post.history.count() == history_count
        mock_embed.assert_called_once_with(post.thumbnail.url)

    @patch("instagram.models.post.generate_image_embedding")
    def test_wrong_dimensions_raise_before_saving(self, mock_embed):
        """A vector that does not fit the column is rejected with a clear error."""
        mock_embed.return_value = ([0.1] * 2048, 42)
        post = self._post_with_thumbnail()

        with pytest.raises(ValueError, match="2048 dimensions"):
            post.generate_embedding()

        post.refresh_from_db()
        assert post.embedding is None

    @patch("instagram.models.post.generate_image_embedding")
    def test_api_errors_propagate(self, mock_embed):
        """OpenRouter errors reach the caller and nothing is saved."""
        mock_embed.side_effect = requests.RequestException("boom")
        post = self._post_with_thumbnail()

        with pytest.raises(requests.RequestException):
            post.generate_embedding()


def _medias():
    return [
        {
            "type": "image",
            "url": "https://cdn.example.com/a.jpg",
            "width": "720",
            "height": 900,
        },
        "not-a-dict",
        {"type": "image"},
        {
            "type": "video",
            "url": "https://cdn.example.com/b.mp4",
            "width": 0,
            "height": None,
        },
    ]


class TestPostCreateMedia(TestCase):
    """Tests for the Post.create_media method."""

    def test_creates_rows_in_media_order(self):
        """Usable items become rows keyed by index, with ids in that order."""
        post = PostFactory(raw_data={"medias": _medias()})

        assert post.create_media() == 2  # noqa: PLR2004

        rows = list(PostMedia.objects.filter(post=post).order_by("id"))
        assert [row.reference for row in rows] == ["0", "3"]
        image, video = rows
        assert image.thumbnail_url == image.media_url == "https://cdn.example.com/a.jpg"
        assert (image.width, image.height) == (720, 900)
        assert video.thumbnail_url == ""
        assert video.media_url == "https://cdn.example.com/b.mp4"
        assert (video.width, video.height) == (None, None)

    def test_second_call_adds_nothing(self):
        """Existing rows are skipped."""
        post = PostFactory(raw_data={"medias": _medias()})
        post.create_media()

        post.create_media()

        assert PostMedia.objects.filter(post=post).count() == 2  # noqa: PLR2004

    def test_without_medias_returns_zero(self):
        """raw_data without a medias list creates nothing."""
        for raw_data in (None, {}, {"medias": None}):
            post = PostFactory(raw_data=raw_data)

            assert post.create_media() == 0
            assert not PostMedia.objects.filter(post=post).exists()


class TestPostMediaDownloadMedia(TestCase):
    """Tests for the PostMedia.download_media method."""

    def setUp(self):
        self.storage = InMemoryStorage()
        patcher = patch.object(
            PostMedia._meta.get_field("media"),  # noqa: SLF001
            "storage",
            self.storage,
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    @patch("instagram.models.post.download_file_from_url")
    def test_downloads_and_saves_name(self, mock_download):
        """The file is stored as is and its name written to the row."""
        mock_download.return_value = (b"video-bytes", "mp4")
        post_media = PostMediaFactory()

        saved_name = post_media.download_media()

        assert saved_name.endswith(".mp4")
        assert PostMedia.objects.get(pk=post_media.pk).media.name == saved_name
        mock_download.assert_called_once_with(post_media.media_url)

    @patch("instagram.models.post.download_file_from_url")
    def test_saves_size_from_the_file(self, mock_download):
        """width and height come from the downloaded file."""
        mock_download.return_value = (_make_video_bytes(), "mp4")
        post_media = PostMediaFactory(width=None, height=None)

        post_media.download_media()

        post_media.refresh_from_db()
        assert (post_media.width, post_media.height) == (32, 32)

    @patch("instagram.models.post.download_file_from_url")
    def test_unreadable_file_keeps_saveapi_size(self, mock_download):
        """When the size cannot be read, the SaveAPI values stay."""
        mock_download.return_value = (b"not media", "bin")
        post_media = PostMediaFactory(width=720, height=1280)

        post_media.download_media()

        post_media.refresh_from_db()
        assert (post_media.width, post_media.height) == (720, 1280)

    @patch("instagram.models.post.download_file_from_url")
    def test_skips_without_url_existing_file_or_failure(self, mock_download):
        """Nothing is saved without a URL, with a file, or when download fails."""
        assert PostMediaFactory(media_url="").download_media() is None
        existing = PostMediaFactory()
        existing.media.name = "posts/x/a.mp4"
        assert existing.download_media() is None
        mock_download.assert_not_called()

        mock_download.return_value = (None, None)
        failed = PostMediaFactory()
        assert failed.download_media() is None
        assert not PostMedia.objects.get(pk=failed.pk).media

    @patch("instagram.models.post.download_file_from_url")
    def test_loser_of_race_deletes_its_file(self, mock_download):
        """If another worker saved a file first, the new file is removed."""
        mock_download.return_value = (b"video-bytes", "mp4")
        post_media = PostMediaFactory()
        PostMedia.objects.filter(pk=post_media.pk).update(media="posts/x/winner.mp4")

        assert post_media.download_media() is None
        assert (
            PostMedia.objects.get(pk=post_media.pk).media.name == "posts/x/winner.mp4"
        )
        _, files = self.storage.listdir(f"posts/{post_media.post.user.username}")
        assert files == []


class TestPostMediaGenerateThumbnail(TestCase):
    """Tests for the PostMedia.generate_thumbnail method."""

    def setUp(self):
        self.storage = InMemoryStorage()
        for field in ("media", "thumbnail"):
            patcher = patch.object(
                PostMedia._meta.get_field(field),  # noqa: SLF001
                "storage",
                self.storage,
            )
            patcher.start()
            self.addCleanup(patcher.stop)

    def _with_media(self, content, name):
        post_media = PostMediaFactory()
        post_media.media.save(name, ContentFile(content), save=False)
        PostMedia.objects.filter(pk=post_media.pk).update(media=post_media.media.name)
        return post_media

    def _jpeg(self):
        buffer = BytesIO()
        Image.new("RGB", (20, 10)).save(buffer, "JPEG")
        return buffer.getvalue()

    def _stored_files(self, post_media):
        return self.storage.listdir(f"posts/{post_media.post.user.username}")[1]

    def test_image_is_its_own_thumbnail(self):
        """An image row points thumbnail at the media file without a new upload."""
        post_media = self._with_media(self._jpeg(), "a.jpg")

        name = post_media.generate_thumbnail()

        assert name == post_media.media.name
        assert PostMedia.objects.get(pk=post_media.pk).thumbnail.name == name
        assert len(self._stored_files(post_media)) == 1

    def test_video_gets_a_jpeg_frame(self):
        """A video, even one stored as .bin, gets one JPEG frame as thumbnail."""
        for name in ("clip.mp4", "clip.bin"):
            post_media = self._with_media(_make_video_bytes(), name)

            thumbnail = post_media.generate_thumbnail()

            assert thumbnail.endswith(".jpg")
            with self.storage.open(thumbnail) as stored:
                assert Image.open(stored).format == "JPEG"

    def test_skips_without_media_or_with_thumbnail(self):
        """Nothing happens without a media file or when a thumbnail exists."""
        assert PostMediaFactory().generate_thumbnail() is None
        post_media = self._with_media(self._jpeg(), "a.jpg")
        post_media.thumbnail.name = "posts/x/existing.jpg"
        assert post_media.generate_thumbnail() is None

    def test_unreadable_file_saves_nothing(self):
        """A file that is neither an image nor a decodable video is left alone."""
        post_media = self._with_media(b"not media", "a.bin")

        assert post_media.generate_thumbnail() is None
        assert not PostMedia.objects.get(pk=post_media.pk).thumbnail

    def test_missing_file_returns_none(self):
        """A media name whose file is gone from storage does not raise."""
        post_media = PostMediaFactory()
        PostMedia.objects.filter(pk=post_media.pk).update(media="posts/x/gone.mp4")
        post_media.refresh_from_db()

        assert post_media.generate_thumbnail() is None

    def test_lost_race_deletes_only_the_new_frame(self):
        """A frame uploaded by the losing worker is deleted; media files stay."""
        video = self._with_media(_make_video_bytes(), "clip.mp4")
        image = self._with_media(self._jpeg(), "a.jpg")
        for row in (video, image):
            PostMedia.objects.filter(pk=row.pk).update(thumbnail="posts/x/winner.jpg")

        assert video.generate_thumbnail() is None
        assert image.generate_thumbnail() is None
        assert self.storage.exists(video.media.name)
        assert self.storage.exists(image.media.name)
        assert len(self._stored_files(video)) == 1


class TestPostArchiveFromInstagramRaw(TestCase):
    """Tests for Post.archive_from_instagram_raw."""

    def _sample_raw_data(self, **overrides):
        data = {
            "source": "api_v1_media_info",
            "pk": "4035036114023448895",
            "shortcode": "Df_U_eYPYE_",
            "mediaType": "image",
            "takenAt": 1795719601,
            "takenAtIso": "2026-11-26T19:00:01.000Z",
            "caption": "Hello\x00world",
            "owner": {
                "id": "41593085177",
                "username": "kten001",
                "fullName": "k-ten@",
                "isPrivate": False,
                "isVerified": True,
                "profilePicUrl": "https://instagram.fdps8-1.fna.fbcdn.net/avatar.jpg",
            },
            "media": [
                {
                    "index": 0,
                    "id": "4035036114023448895_41593085177",
                    "mediaType": "image",
                    "width": 3072,
                    "height": 4096,
                    "imageUrl": "https://instagram.fdps8-1.fna.fbcdn.net/photo.jpg",
                },
            ],
        }
        data.update(overrides)
        return data

    def test_creates_owner_post_and_post_media(self):
        raw_data = self._sample_raw_data()

        post, created = Post.archive_from_instagram_raw(raw_data)

        assert created is True
        assert post.id == "4035036114023448895"
        assert post.user.username == "kten001"
        assert post.user.instagram_id == "41593085177"
        assert post.variant == Post.POST_VARIANT_NORMAL
        assert post.caption == "Helloworld"
        assert post.thumbnail_url == "https://instagram.fdps8-1.fna.fbcdn.net/photo.jpg"
        assert post.width == 3072  # noqa: PLR2004
        assert post.height == 4096  # noqa: PLR2004
        assert post.post_created_at == datetime.fromtimestamp(1795719601, tz=UTC)
        assert post.raw_data["caption"] == "Helloworld"

        media = PostMedia.objects.get(post=post)
        assert media.reference == "0"
        assert media.media_url == "https://instagram.fdps8-1.fna.fbcdn.net/photo.jpg"
        assert (
            media.thumbnail_url == "https://instagram.fdps8-1.fna.fbcdn.net/photo.jpg"
        )
        assert media.width == 3072  # noqa: PLR2004
        assert media.height == 4096  # noqa: PLR2004

    def test_existing_post_is_reused_without_overwriting(self):
        existing = PostFactory(id="4035036114023448895", caption="keep-me")

        post, created = Post.archive_from_instagram_raw(
            self._sample_raw_data(caption="new-caption"),
        )

        assert created is False
        assert post.pk == existing.pk
        existing.refresh_from_db()
        assert existing.caption == "keep-me"
        assert not PostMedia.objects.filter(post=existing).exists()

    def test_taken_at_iso_fallback_and_null_index(self):
        raw_data = self._sample_raw_data(
            takenAt=1e20,
            takenAtIso="2026-11-26T19:00:01.000Z",
            media=[
                {
                    "index": None,
                    "mediaType": "image",
                    "width": None,
                    "height": None,
                    "imageUrl": "https://instagram.fdps8-1.fna.fbcdn.net/photo.jpg",
                },
            ],
        )

        post, created = Post.archive_from_instagram_raw(raw_data)

        assert created is True
        assert post.post_created_at == datetime(2026, 11, 26, 19, 0, 1, tzinfo=UTC)
        media = PostMedia.objects.get(post=post)
        assert media.reference == "0"

    def test_invalid_taken_at_iso_does_not_raise(self):
        raw_data = self._sample_raw_data(
            pk="4035036114023448896",
            takenAt=None,
            takenAtIso="2026-02-30T12:00:00Z",
        )

        post, created = Post.archive_from_instagram_raw(raw_data)

        assert created is True
        assert post.post_created_at is not None

    def test_creates_single_video_post_and_post_media(self):
        raw_data = self._sample_raw_data(
            pk="4028064564506286393",
            shortcode="Dfmj2E7vFk5",
            mediaType="video",
            productType="clips",
            owner={"id": "79648247182", "username": "spritecook.ai"},
            media=[
                {
                    "index": 0,
                    "mediaType": "video",
                    "width": 1080,
                    "height": 1920,
                    "imageUrl": "https://instagram.fdps8-1.fna.fbcdn.net/cover.jpg",
                    "videoUrl": "https://instagram.fdps8-1.fna.fbcdn.net/video.mp4",
                },
            ],
        )

        post, created = Post.archive_from_instagram_raw(raw_data)

        assert created is True
        assert post.variant == Post.POST_VARIANT_VIDEO
        assert post.thumbnail_url == "https://instagram.fdps8-1.fna.fbcdn.net/cover.jpg"
        assert post.width == 1080  # noqa: PLR2004
        assert post.height == 1920  # noqa: PLR2004

        media = PostMedia.objects.get(post=post)
        assert media.reference == "0"
        assert media.media_url == "https://instagram.fdps8-1.fna.fbcdn.net/video.mp4"
        assert (
            media.thumbnail_url == "https://instagram.fdps8-1.fna.fbcdn.net/cover.jpg"
        )

    def test_video_without_image_url_falls_back_post_thumbnail_to_video_url(self):
        raw_data = self._sample_raw_data(
            pk="4028064564506286394",
            mediaType="video",
            media=[
                {
                    "index": 0,
                    "mediaType": "video",
                    "width": 1080,
                    "height": 1920,
                    "imageUrl": "",
                    "videoUrl": "https://instagram.fdps8-1.fna.fbcdn.net/video.mp4",
                },
            ],
        )

        post, created = Post.archive_from_instagram_raw(raw_data)

        assert created is True
        assert post.variant == Post.POST_VARIANT_VIDEO
        assert post.thumbnail_url == "https://instagram.fdps8-1.fna.fbcdn.net/video.mp4"

        media = PostMedia.objects.get(post=post)
        assert media.media_url == "https://instagram.fdps8-1.fna.fbcdn.net/video.mp4"
        assert media.thumbnail_url == ""

    def test_creates_all_video_carousel_in_order(self):
        video_items = [
            {
                "index": idx,
                "mediaType": "video",
                "width": 1912,
                "height": 1078,
                "imageUrl": f"https://instagram.fdps8-1.fna.fbcdn.net/cover_{idx}.jpg",
                "videoUrl": f"https://instagram.fdps8-1.fna.fbcdn.net/clip_{idx}.mp4",
            }
            for idx in range(7)
        ]
        raw_data = self._sample_raw_data(
            pk="4038962894859887720",
            shortcode="DgNR1qBG2Ro",
            mediaType="carousel",
            productType="carousel_container",
            owner={"id": "45374573700", "username": "openai"},
            media=video_items,
        )

        post, created = Post.archive_from_instagram_raw(raw_data)

        assert created is True
        assert post.variant == Post.POST_VARIANT_CAROUSEL
        assert (
            post.thumbnail_url == "https://instagram.fdps8-1.fna.fbcdn.net/cover_0.jpg"
        )
        assert post.width == 1912  # noqa: PLR2004
        assert post.height == 1078  # noqa: PLR2004

        rows = list(PostMedia.objects.filter(post=post).order_by("id"))
        assert len(rows) == 7  # noqa: PLR2004
        for idx, row in enumerate(rows):
            assert row.reference == str(idx)
            assert row.media_url == (
                f"https://instagram.fdps8-1.fna.fbcdn.net/clip_{idx}.mp4"
            )
            assert row.thumbnail_url == (
                f"https://instagram.fdps8-1.fna.fbcdn.net/cover_{idx}.jpg"
            )

    def test_mixed_carousel_with_null_and_duplicate_indices_uses_position(self):
        raw_data = self._sample_raw_data(
            pk="4038962894859887721",
            mediaType="carousel",
            media=[
                {
                    "index": None,
                    "mediaType": "image",
                    "width": 1080,
                    "height": 1350,
                    "imageUrl": "https://instagram.fdps8-1.fna.fbcdn.net/slide0.jpg",
                    "videoUrl": "",
                },
                {
                    "index": 0,
                    "mediaType": "video",
                    "width": 1080,
                    "height": 1350,
                    "imageUrl": "https://instagram.fdps8-1.fna.fbcdn.net/slide1_cover.jpg",
                    "videoUrl": "https://instagram.fdps8-1.fna.fbcdn.net/slide1.mp4",
                },
                {
                    "index": 0,
                    "mediaType": "image",
                    "width": 1080,
                    "height": 1350,
                    "imageUrl": "https://instagram.fdps8-1.fna.fbcdn.net/slide2.jpg",
                    "videoUrl": "",
                },
            ],
        )

        post, created = Post.archive_from_instagram_raw(raw_data)

        assert created is True
        assert post.variant == Post.POST_VARIANT_CAROUSEL
        rows = list(PostMedia.objects.filter(post=post).order_by("id"))
        assert [row.reference for row in rows] == ["0", "1", "2"]
        assert rows[0].media_url == "https://instagram.fdps8-1.fna.fbcdn.net/slide0.jpg"
        assert rows[1].media_url == "https://instagram.fdps8-1.fna.fbcdn.net/slide1.mp4"
        assert rows[1].thumbnail_url == (
            "https://instagram.fdps8-1.fna.fbcdn.net/slide1_cover.jpg"
        )
        assert rows[2].media_url == "https://instagram.fdps8-1.fna.fbcdn.net/slide2.jpg"

    def test_dimensions_fallback_and_safety_bounds(self):
        fallback_raw = self._sample_raw_data(
            pk="4038962894859887722",
            mediaType="video",
            dimensions={"width": 720, "height": 1280},
            media=[
                {
                    "mediaType": "video",
                    "width": None,
                    "height": None,
                    "imageUrl": "https://instagram.fdps8-1.fna.fbcdn.net/c.jpg",
                    "videoUrl": "https://instagram.fdps8-1.fna.fbcdn.net/v.mp4",
                },
            ],
        )
        post_fallback, _ = Post.archive_from_instagram_raw(fallback_raw)
        assert post_fallback.width == 720  # noqa: PLR2004
        assert post_fallback.height == 1280  # noqa: PLR2004

        partial_raw = self._sample_raw_data(
            pk="4038962894859887723",
            mediaType="image",
            dimensions={"width": 720, "height": 1280},
            media=[
                {
                    "mediaType": "image",
                    "width": 1080,
                    "height": None,
                    "imageUrl": "https://instagram.fdps8-1.fna.fbcdn.net/photo.jpg",
                },
            ],
        )
        post_partial, _ = Post.archive_from_instagram_raw(partial_raw)
        assert post_partial.width == 1080  # noqa: PLR2004
        assert post_partial.height is None

        bad_dims_raw = self._sample_raw_data(
            pk="4038962894859887724",
            mediaType="video",
            dimensions={"width": 2_147_483_648, "height": True},
            media=[
                {
                    "mediaType": "video",
                    "width": 1e20,
                    "height": None,
                    "imageUrl": "https://instagram.fdps8-1.fna.fbcdn.net/c.jpg",
                    "videoUrl": "https://instagram.fdps8-1.fna.fbcdn.net/v.mp4",
                },
            ],
        )
        post_bad_dims, _ = Post.archive_from_instagram_raw(bad_dims_raw)
        assert post_bad_dims.width is None
        assert post_bad_dims.height is None

        from instagram.utils import positive_int  # noqa: PLC0415

        assert positive_int(float("inf")) is None
        assert positive_int(value=True) is None
        assert positive_int(2_147_483_648) is None

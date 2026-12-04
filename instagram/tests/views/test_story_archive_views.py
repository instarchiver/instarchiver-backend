import copy
import json
from datetime import UTC
from datetime import datetime
from unittest.mock import patch

from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from kombu.exceptions import OperationalError
from rest_framework import status
from rest_framework.test import APIClient

from archive_requests.models import StoryArchiveRequest
from archive_requests.tasks import process_story_archive_request
from core.users.tests.factories import UserFactory
from instagram.models import Story
from instagram.models import User as InstagramUser
from instagram.tests.factories import StoryFactory
from instagram.views.stories import StoryListView

CDN = "https://instagram.fdps8-1.fna.fbcdn.net"
IMAGE_URL = f"{CDN}/v/t51.82787-15/938307056_n.jpg?stp=dst-jpg_e35&oh=abc"
VIDEO_URL = f"{CDN}/o1/v/t2/f2/m86/story_video.mp4?efg=xyz"
STORY_PK = "4042413367862440740"


def _raw_story(**overrides):
    """Build a raw story payload shaped like the browser extension sends."""
    payload = {
        "source": "api_v1_media_info",
        "url": f"https://www.instagram.com/stories/theodevoid/{STORY_PK}/",
        "id": f"{STORY_PK}_242716680",
        "pk": STORY_PK,
        "mediaType": "image",
        "productType": "story",
        "takenAt": 1796113246,
        "caption": None,
        "owner": {
            "id": "242716680",
            "username": "theodevoid",
            "fullName": "theodore rivaldo",
            "isPrivate": False,
            "isVerified": True,
            "profilePicUrl": f"{CDN}/v/t51.82787-19/avatar.jpg",
        },
        "media": [
            {
                "index": 0,
                "mediaType": "image",
                "width": 1179,
                "height": 2096,
                "imageUrl": IMAGE_URL,
                "videoUrl": None,
            },
        ],
        "raw": {"pk": STORY_PK, "product_type": "story"},
    }
    payload.update(overrides)
    return payload


def _video_story(image_url=IMAGE_URL):
    return _raw_story(
        mediaType="video",
        media=[{"mediaType": "video", "imageUrl": image_url, "videoUrl": VIDEO_URL}],
    )


def _story_id(url):
    return InstagramUser._get_story_id_from_media_url(url)  # noqa: SLF001


@patch("instagram.signals.story.download_story_media_from_url.delay")
@patch("instagram.signals.story.download_story_thumbnail_from_url.delay")
@patch("instagram.signals.user.update_profile_picture_from_url.delay")
class StoryArchiveViewTest(TestCase):
    """Tests for POST /instagram/stories/ and the task it queues."""

    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.url = reverse("instagram:story_list")
        self.django_user = UserFactory()
        self.client.force_authenticate(user=self.django_user)

    def _post(self, data, client=None):
        """POST without running the queued task.

        Returns:
            tuple: (response, mock of process_story_archive_request.delay)
        """
        with patch.object(process_story_archive_request, "delay") as mock_delay:
            response = (client or self.client).post(self.url, data, format="json")
        return response, mock_delay

    def _archive(self, raw):
        """POST, then run the queued task with JSON-encoded args like Redis would.

        Returns:
            StoryArchiveRequest: the row after processing
        """
        response, mock_delay = self._post({"raw": raw})
        assert response.status_code == status.HTTP_202_ACCEPTED, response.data
        args = json.loads(json.dumps(mock_delay.call_args.args))
        with self.captureOnCommitCallbacks(execute=True):
            process_story_archive_request.apply(args=args)
        return StoryArchiveRequest.objects.get(pk=response.data["id"])

    def test_image_story_is_logged_and_archived(
        self,
        mock_avatar,
        mock_thumb,
        mock_media,
    ):
        archive_request = self._archive(_raw_story())

        assert archive_request.status == StoryArchiveRequest.STATUS_SUCCESS
        assert archive_request.created is True
        assert archive_request.user == self.django_user
        assert archive_request.url.endswith(f"/{STORY_PK}/")
        story = archive_request.story
        assert story.story_id == _story_id(IMAGE_URL)
        assert story.media_url == IMAGE_URL
        assert story.thumbnail_url == IMAGE_URL
        assert story.story_created_at == datetime.fromtimestamp(1796113246, tz=UTC)
        assert story.raw_api_data["pk"] == STORY_PK
        assert story.user.username == "theodevoid"
        assert story.user.instagram_id == "242716680"
        mock_thumb.assert_called_once_with(story.story_id)
        mock_media.assert_called_once_with(story.story_id)

    def test_trailing_underscore_owner_is_archived(self, *mocks):
        raw = _raw_story(
            url=f"https://www.instagram.com/stories/sofia1801_/{STORY_PK}/",
        )
        raw["owner"]["username"] = "sofia1801_"
        archive_request = self._archive(raw)
        assert archive_request.status == StoryArchiveRequest.STATUS_SUCCESS
        assert archive_request.story.user.username == "sofia1801_"

    def test_video_story_uses_video_url_and_cover(self, *mocks):
        story = self._archive(_video_story()).story
        assert story.story_id == _story_id(VIDEO_URL)
        assert story.media_url == VIDEO_URL
        assert story.thumbnail_url == IMAGE_URL

        Story.objects.all().delete()
        story = self._archive(_video_story(image_url=None)).story
        assert story.media_url == VIDEO_URL
        assert story.thumbnail_url == ""

    def test_image_story_ignores_stray_video_url(self, *mocks):
        raw = _raw_story()
        raw["media"][0]["videoUrl"] = VIDEO_URL
        story = self._archive(raw).story
        assert story.media_url == IMAGE_URL
        assert story.story_id == _story_id(IMAGE_URL)

    def test_existing_story_is_not_created_again(self, *mocks):
        first = self._archive(_raw_story())
        # Same media path, new CDN signature.
        raw = _raw_story()
        raw["media"][0]["imageUrl"] = IMAGE_URL.replace("oh=abc", "oh=def")
        second = self._archive(raw)

        assert second.created is False
        assert second.story == first.story
        assert Story.objects.count() == 1

    def test_story_stored_under_pk_counts_as_archived(self, *mocks):
        existing = StoryFactory(story_id=STORY_PK)
        archive_request = self._archive(_raw_story())
        assert archive_request.created is False
        assert archive_request.story == existing
        assert Story.objects.count() == 1

    def test_missing_taken_at_falls_back_to_now(self, *mocks):
        story = self._archive(_raw_story(takenAt=None)).story
        assert story.story_created_at is not None

    def test_invalid_payloads_return_400_and_are_not_logged(self, *mocks):
        bad_owner = _raw_story()
        bad_owner["owner"]["username"] = "bad user!"
        double_dot_owner = _raw_story()
        double_dot_owner["owner"]["username"] = "_.._"
        reserved_owner = _raw_story()
        reserved_owner["owner"]["username"] = "stories"
        no_owner = _raw_story()
        del no_owner["owner"]
        two_items = _raw_story()
        two_items["media"] = two_items["media"] * 2
        cases = [
            {},
            {"raw": None},
            {"raw": _raw_story(productType="feed")},
            {"raw": _raw_story(mediaType="carousel")},
            {"raw": _raw_story(pk="abc")},
            {"raw": _raw_story(url=["not", "a", "string"])},
            {"raw": bad_owner},
            {"raw": double_dot_owner},
            {"raw": reserved_owner},
            {"raw": no_owner},
            {"raw": two_items},
            {"raw": _raw_story(media=[{"mediaType": "image", "imageUrl": ""}])},
            {
                "raw": _raw_story(
                    mediaType="video",
                    media=[{"mediaType": "video", "imageUrl": IMAGE_URL}],
                ),
            },
        ]
        for payload in cases:
            response, mock_delay = self._post(copy.deepcopy(payload))
            assert response.status_code == status.HTTP_400_BAD_REQUEST, payload
            mock_delay.assert_not_called()

        assert not StoryArchiveRequest.objects.exists()

    def test_unauthenticated_request_is_rejected(self, *mocks):
        response, mock_delay = self._post({"raw": _raw_story()}, client=APIClient())
        assert response.status_code == status.HTTP_403_FORBIDDEN
        mock_delay.assert_not_called()
        assert not StoryArchiveRequest.objects.exists()

    @patch.object(StoryListView, "MAX_STORY_ARCHIVES_PER_DAY", 1)
    def test_daily_quota_is_enforced_per_user(self, *mocks):
        StoryArchiveRequest.objects.create(
            user=self.django_user,
            status=StoryArchiveRequest.STATUS_SUCCESS,
            created=True,
        )
        response, mock_delay = self._post({"raw": _raw_story()})
        assert response.status_code == status.HTTP_429_TOO_MANY_REQUESTS
        mock_delay.assert_not_called()
        rejected = StoryArchiveRequest.objects.get(
            status=StoryArchiveRequest.STATUS_REJECTED,
        )
        assert rejected.response_status_code == status.HTTP_429_TOO_MANY_REQUESTS

        other_client = APIClient()
        other_client.force_authenticate(user=UserFactory())
        other_response, _ = self._post({"raw": _raw_story()}, client=other_client)
        assert other_response.status_code == status.HTTP_202_ACCEPTED

    def test_broker_down_returns_503_and_marks_request_failed(self, *mocks):
        with patch.object(
            process_story_archive_request,
            "delay",
            side_effect=OperationalError("broker down"),
        ):
            response = self.client.post(self.url, {"raw": _raw_story()}, format="json")

        assert response.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
        archive_request = StoryArchiveRequest.objects.get()
        assert archive_request.status == StoryArchiveRequest.STATUS_FAILED
        assert archive_request.error_code == "BROKER_UNAVAILABLE"

    def test_task_skips_non_pending_row(self, *mocks):
        archive_request = StoryArchiveRequest.objects.create(
            user=self.django_user,
            status=StoryArchiveRequest.STATUS_SUCCESS,
        )
        result = process_story_archive_request.apply(
            args=[archive_request.pk, {"raw": _raw_story()}],
        ).get()
        assert result["skipped"] is True
        assert not Story.objects.exists()

    def test_task_marks_row_failed_on_error(self, *mocks):
        archive_request = StoryArchiveRequest.objects.create(
            user=self.django_user,
            status=StoryArchiveRequest.STATUS_PENDING,
        )
        with patch.object(
            Story,
            "archive_from_instagram_raw",
            side_effect=ValueError("boom"),
        ):
            result = process_story_archive_request.apply(
                args=[archive_request.pk, {"raw": _raw_story()}],
            ).get()

        archive_request.refresh_from_db()
        assert result["success"] is False
        assert archive_request.status == StoryArchiveRequest.STATUS_FAILED
        assert archive_request.error_code == "INVALID_RESPONSE"
        assert archive_request.error_message == "boom"

    def test_get_list_still_works(self, *mocks):
        StoryFactory()
        response = self.client.get(self.url)
        assert response.status_code == status.HTTP_200_OK
        assert len(response.data["results"]) == 1

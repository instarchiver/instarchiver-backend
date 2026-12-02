from unittest.mock import patch

import pytest
import requests
from celery.exceptions import Retry
from celery.exceptions import SoftTimeLimitExceeded
from django.core.exceptions import ImproperlyConfigured
from django.test import TestCase
from kombu.exceptions import OperationalError

from archive_requests.models import PostArchiveRequest
from archive_requests.tasks import process_post_archive_request
from core.users.tests.factories import UserFactory
from core.utils.saveapi import SaveAPIError
from instagram.models import Post
from instagram.serializers.posts import CreatePostSerializer
from instagram.tests.factories import PostFactory

URL = "https://www.instagram.com/share/Token123/"
RAW = {
    "pk": "4035036114023448895",
    "mediaType": "image",
    "caption": "Single image caption",
    "owner": {
        "id": "41593085177",
        "username": "kten001",
        "profilePicUrl": "https://instagram.fdps8-1.fna.fbcdn.net/avatar.jpg",
    },
    "media": [
        {
            "index": 0,
            "mediaType": "image",
            "imageUrl": "https://instagram.fdps8-1.fna.fbcdn.net/photo.jpg",
        },
    ],
}


def _validated(payload):
    serializer = CreatePostSerializer(data=payload)
    serializer.is_valid(raise_exception=True)
    return serializer.validated_data


class ProcessPostArchiveRequestTest(TestCase):
    def setUp(self):
        self.archive_request = PostArchiveRequest.objects.create(
            user=UserFactory(),
            status=PostArchiveRequest.STATUS_PENDING,
        )

    def _run_eager(self, data):
        result = process_post_archive_request.apply(
            args=[self.archive_request.pk, data],
        ).get()
        self.archive_request.refresh_from_db()
        return result

    @patch("archive_requests.tasks.queue_post_pipeline")
    @patch("instagram.signals.user.update_profile_picture_from_url.delay")
    def test_raw_success_saves_post_and_marks_success(
        self,
        mock_avatar_delay,
        mock_pipeline,
    ):
        with self.captureOnCommitCallbacks(execute=True):
            result = self._run_eager(_validated({"raw": RAW}))

        assert result["success"] is True
        mock_avatar_delay.assert_called_once()
        mock_pipeline.assert_called_once_with("4035036114023448895")
        assert self.archive_request.status == PostArchiveRequest.STATUS_SUCCESS
        assert self.archive_request.post_id == "4035036114023448895"
        assert self.archive_request.created is True

    @patch("archive_requests.tasks.queue_post_pipeline")
    @patch("instagram.models.post.fetch_post_detail")
    def test_existing_post_marks_success_not_created(self, mock_fetch, mock_pipeline):
        PostFactory(id="4035036114023448895")

        with self.captureOnCommitCallbacks(execute=True):
            self._run_eager(_validated({"raw": RAW}))

        mock_pipeline.assert_not_called()

        assert self.archive_request.status == PostArchiveRequest.STATUS_SUCCESS
        assert self.archive_request.created is False
        mock_fetch.assert_not_called()

    @patch("instagram.models.post.fetch_post_detail")
    def test_non_pending_row_is_skipped(self, mock_fetch):
        for status in (
            PostArchiveRequest.STATUS_PROCESSING,
            PostArchiveRequest.STATUS_SUCCESS,
            PostArchiveRequest.STATUS_FAILED,
            PostArchiveRequest.STATUS_REJECTED,
        ):
            self.archive_request.set_status(status)

            result = self._run_eager(_validated({"url": URL}))

            assert result["skipped"] is True
            assert self.archive_request.status == status
        mock_fetch.assert_not_called()

    @patch("instagram.models.post.fetch_post_detail")
    def test_errors_mark_failed_with_code(self, mock_fetch):
        cases = [
            (ImproperlyConfigured("SaveAPI URL missing"), "NOT_CONFIGURED"),
            (
                SaveAPIError("RATE_LIMITED", "slow down", status_code=429),
                "RATE_LIMITED",
            ),
            (SaveAPIError("NOT_FOUND", "missing", status_code=404), "NOT_FOUND"),
            (SaveAPIError("INVALID_URL", "bad url", status_code=400), "INVALID_URL"),
            (
                SaveAPIError("HTTP_502", "bad gateway", status_code=502),
                "UPSTREAM_ERROR",
            ),
            (requests.Timeout("timed out"), "UPSTREAM_TIMEOUT"),
            (requests.ConnectionError("refused"), "UPSTREAM_ERROR"),
            (SoftTimeLimitExceeded(), "UNEXPECTED_ERROR"),
        ]

        for exc, expected_code in cases:
            self.archive_request.set_status(PostArchiveRequest.STATUS_PENDING)
            mock_fetch.side_effect = exc

            result = self._run_eager(_validated({"url": URL}))

            assert result["success"] is False
            assert self.archive_request.status == PostArchiveRequest.STATUS_FAILED
            assert self.archive_request.error_code == expected_code

    @patch("instagram.models.post.fetch_post_detail")
    def test_malformed_saveapi_payloads_fail_and_save_nothing(self, mock_fetch):
        for payload in (
            "not-a-dict",
            {"success": False, "error": "rate limited"},
            {"success": True, "video_id": True, "meta": ["not", "a", "dict"]},
            {"success": True, "video_id": "1", "meta": {"username": "../admin"}},
        ):
            self.archive_request.set_status(PostArchiveRequest.STATUS_PENDING)
            mock_fetch.return_value = payload

            self._run_eager(_validated({"url": URL}))

            assert self.archive_request.status == PostArchiveRequest.STATUS_FAILED
            assert self.archive_request.error_code == "INVALID_RESPONSE"
        assert not Post.objects.exists()


@patch("instagram.models.post.fetch_post_detail")
class ProcessPostArchiveRequestRetryTest(TestCase):
    """Runs the task body with a worker request context (not eager)."""

    def setUp(self):
        self.archive_request = PostArchiveRequest.objects.create(
            user=UserFactory(),
            status=PostArchiveRequest.STATUS_PENDING,
        )
        self.data = _validated({"url": URL})

    def test_retryable_error_sets_pending_and_retries(self, mock_fetch):
        mock_fetch.side_effect = requests.Timeout("timed out")

        with (
            patch.object(
                process_post_archive_request,
                "retry",
                return_value=Retry(),
            ) as mock_retry,
            pytest.raises(Retry),
        ):
            process_post_archive_request.run(self.archive_request.pk, self.data)

        mock_retry.assert_called_once()
        assert mock_retry.call_args.kwargs["countdown"] == 60  # noqa: PLR2004
        self.archive_request.refresh_from_db()
        assert self.archive_request.status == PostArchiveRequest.STATUS_PENDING

    def test_rate_limit_with_retry_after_requeues(self, mock_fetch):
        mock_fetch.side_effect = SaveAPIError(
            "RATE_LIMITED",
            "slow down",
            status_code=429,
            retryable=True,
            retry_after=15,
        )

        with patch.object(process_post_archive_request, "apply_async") as mock_apply:
            result = process_post_archive_request.run(
                self.archive_request.pk,
                self.data,
            )

        assert result["rescheduled"] is True
        mock_apply.assert_called_once_with(
            args=[self.archive_request.pk, self.data],
            countdown=15,
        )
        self.archive_request.refresh_from_db()
        assert self.archive_request.status == PostArchiveRequest.STATUS_PENDING

    def test_requeue_failure_marks_failed(self, mock_fetch):
        mock_fetch.side_effect = SaveAPIError(
            "RATE_LIMITED",
            "slow down",
            status_code=429,
            retry_after=15,
        )

        with patch.object(
            process_post_archive_request,
            "apply_async",
            side_effect=OperationalError("broker down"),
        ):
            result = process_post_archive_request.run(
                self.archive_request.pk,
                self.data,
            )

        assert result["success"] is False
        self.archive_request.refresh_from_db()
        assert self.archive_request.status == PostArchiveRequest.STATUS_FAILED
        assert self.archive_request.error_code == "RATE_LIMITED"

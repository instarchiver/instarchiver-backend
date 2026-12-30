import json
from datetime import timedelta
from unittest.mock import patch

from django.core.cache import cache
from django.test import Client
from django.test import TestCase
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from kombu.exceptions import OperationalError
from rest_framework import status
from rest_framework.test import APIClient

from archive_requests.models import PostArchiveRequest
from archive_requests.tasks import process_post_archive_request
from core.users.tests.factories import UserFactory
from instagram.models import Post
from instagram.models import PostMedia
from instagram.models import User as InstagramUser
from instagram.tests.factories import InstagramUserFactory
from instagram.tests.factories import PostFactory
from instagram.utils import shortcode_to_media_id
from settings.models import ArchiveSetting


def _saveapi_post_response(**overrides):
    """Build a valid SaveAPI /v1/download post payload."""
    meta = {
        "text": "Archived caption",
        "thumbnail": "https://cdn.example.com/thumb.jpg",
        "published_at": 1794276049,
        "username": "Alice.Example",
        "author": "Alice Example",
        "author_url": "https://www.instagram.com/alice.example/",
        "author_avatar": "https://cdn.example.com/avatar.jpg",
        "author_verified": True,
    }
    if "meta" in overrides and isinstance(overrides["meta"], dict):
        meta = {**meta, **overrides.pop("meta")}
    payload = {
        "success": True,
        "platform": "instagram",
        "type": "album",
        "video_id": "4027001720088057574",
        "meta": meta,
        "medias": [
            {"type": "image", "url": "https://cdn.example.com/1.jpg"},
            {"type": "video", "url": "https://cdn.example.com/2.mp4"},
        ],
        "credits": {"spent": 1, "remaining": 99},
    }
    payload.update(overrides)
    return payload


class PostArchiveViewTest(TestCase):
    """Tests for POST /instagram/posts/ and the task it queues."""

    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.url = reverse("instagram:post_list")
        self.django_user = UserFactory()
        self.client.force_authenticate(user=self.django_user)

    def _post(self, data, client=None, **extra):
        """POST without running the queued task.

        Returns:
            tuple: (response, mock of process_post_archive_request.delay)
        """
        with patch.object(process_post_archive_request, "delay") as mock_delay:
            response = (client or self.client).post(
                self.url,
                data,
                format="json",
                **extra,
            )
        return response, mock_delay

    def _archive(self, data, client=None):
        """POST, then run the queued task the way a worker would.

        The task arguments go through JSON first, like a Redis message.

        Returns:
            tuple: (response, PostArchiveRequest after processing)
        """
        response, mock_delay = self._post(data, client=client)
        assert response.status_code == status.HTTP_202_ACCEPTED
        mock_delay.assert_called_once()
        args = json.loads(json.dumps(mock_delay.call_args.args))
        with (
            patch("archive_requests.tasks.queue_post_pipeline"),
            self.captureOnCommitCallbacks(execute=True),
        ):
            process_post_archive_request.apply(args=args)
        return response, PostArchiveRequest.objects.get(pk=response.data["id"])

    def _set_daily_limit(self, limit):
        setting = ArchiveSetting.get_solo()
        setting.max_post_archives_per_day = limit
        setting.save()

    def _make_requests(self, count, user=None, **fields):
        fields.setdefault("status", PostArchiveRequest.STATUS_SUCCESS)
        fields.setdefault("created", True)
        return [
            PostArchiveRequest.objects.create(user=user or self.django_user, **fields)
            for _ in range(count)
        ]

    def test_unauthenticated_request_is_rejected_and_not_logged(self):
        unauthenticated = APIClient()
        response, mock_delay = self._post(
            {"url": "https://www.instagram.com/p/C_abc123/"},
            client=unauthenticated,
        )
        assert response.status_code == status.HTTP_403_FORBIDDEN
        assert not PostArchiveRequest.objects.exists()
        mock_delay.assert_not_called()

    def test_invalid_url_returns_400_and_is_not_logged(self):
        for bad_url in (
            "https://www.instagram.com/stories/alice/123/",
            "https://evil.com/p/C_abc123/",
            "https://www.instagram.com/../p/C_abc123/",
        ):
            response, mock_delay = self._post({"url": bad_url})
            assert response.status_code == status.HTTP_400_BAD_REQUEST
            mock_delay.assert_not_called()

        assert not PostArchiveRequest.objects.exists()

    def test_valid_request_is_logged_queued_and_returns_202(self):
        response, mock_delay = self._post(
            {"url": "https://www.instagram.com/p/C_abc123/?utm_source=ig"},
            REMOTE_ADDR="203.0.113.7",
        )

        assert response.status_code == status.HTTP_202_ACCEPTED
        archive_request = PostArchiveRequest.objects.get()
        assert response.data == {
            "id": archive_request.pk,
            "status": PostArchiveRequest.STATUS_PENDING,
        }
        assert archive_request.user == self.django_user
        assert archive_request.url == "https://www.instagram.com/p/C_abc123/"
        assert archive_request.ip_address == "203.0.113.7"
        assert archive_request.response_status_code == status.HTTP_202_ACCEPTED
        assert "utm_source" in archive_request.payload
        mock_delay.assert_called_once_with(
            archive_request.pk,
            {"url": "https://www.instagram.com/p/C_abc123/"},
        )

    def test_invalid_forwarded_ip_is_stored_as_null(self):
        response, _ = self._post(
            {"url": "https://www.instagram.com/p/C_abc123/"},
            HTTP_X_FORWARDED_FOR="foo, 10.0.0.1",
        )

        assert response.status_code == status.HTTP_202_ACCEPTED
        assert PostArchiveRequest.objects.get().ip_address is None

    def test_nul_bytes_and_lone_surrogates_in_raw_are_logged(self):
        payload = self._raw_image_post_payload(caption="bad\x00\ud800caption")

        # json.dumps escapes the surrogate; APIClient's renderer would fail on it.
        with patch.object(process_post_archive_request, "delay"):
            response = self.client.post(
                self.url,
                json.dumps({"raw": payload}),
                content_type="application/json",
            )

        assert response.status_code == status.HTTP_202_ACCEPTED
        logged = PostArchiveRequest.objects.get().payload
        assert "\\u0000" in logged
        assert "\\ud800" in logged

    def test_broker_down_returns_503_and_marks_request_failed(self):
        with patch.object(
            process_post_archive_request,
            "delay",
            side_effect=OperationalError("broker down"),
        ):
            response = self.client.post(
                self.url,
                {"url": "https://www.instagram.com/p/C_abc123/"},
                format="json",
            )

        assert response.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
        archive_request = PostArchiveRequest.objects.get()
        assert archive_request.status == PostArchiveRequest.STATUS_FAILED
        assert archive_request.error_code == "BROKER_UNAVAILABLE"
        assert archive_request.response_status_code == (
            status.HTTP_503_SERVICE_UNAVAILABLE
        )

    @patch("instagram.tasks.post.download_post_media_from_url.delay")
    @patch("instagram.tasks.post.download_post_thumbnail_from_url.delay")
    @patch("instagram.tasks.user.auto_update_user_profile.delay")
    @patch("instagram.models.post.fetch_post_detail")
    def test_archive_new_post_creates_stub_user_and_queues_profile_sync(
        self,
        mock_fetch,
        mock_sync_profile,
        mock_thumb_dl,
        mock_media_dl,
    ):
        mock_fetch.return_value = _saveapi_post_response()

        _, archive_request = self._archive(
            {"url": "https://www.instagram.com/p/C_abc123/?utm_source=ig"},
        )

        assert archive_request.status == PostArchiveRequest.STATUS_SUCCESS
        assert archive_request.created is True
        assert archive_request.post_id == "4027001720088057574"
        post = Post.objects.get(id="4027001720088057574")
        assert post.variant == Post.POST_VARIANT_CAROUSEL

        stub_user = InstagramUser.objects.get(username="alice.example")
        assert stub_user.original_profile_picture_url == ""

        # Stub creation must not have a history_user so add-user quota stays intact.
        initial_history = stub_user.history.order_by("history_date").first()
        assert initial_history is not None
        assert initial_history.history_user is None

        mock_sync_profile.assert_called_once_with(
            str(stub_user.uuid),
            force=True,
            update_posts=False,
        )
        mock_thumb_dl.assert_not_called()
        mock_media_dl.assert_not_called()
        assert PostMedia.objects.filter(post_id="4027001720088057574").count() == 2  # noqa: PLR2004

    @patch("instagram.tasks.user.auto_update_user_profile.delay")
    @patch("instagram.models.post.fetch_post_detail")
    def test_stub_user_creation_does_not_exhaust_add_user_quota(
        self,
        mock_fetch,
        mock_sync_profile,
    ):
        for idx in range(4):
            mock_fetch.return_value = _saveapi_post_response(
                video_id=f"500000000000000000{idx}",
                meta={"username": f"author_{idx}", "author": f"Author {idx}"},
            )
            _, archive_request = self._archive(
                {"url": f"https://www.instagram.com/p/Code{idx}A/"},
            )
            assert archive_request.status == PostArchiveRequest.STATUS_SUCCESS

        with patch(
            "instagram.serializers.users.InstagramUser.update_profile_from_api",
        ):
            add_user_resp = self.client.post(
                reverse("instagram:user_list"),
                {"username": "manual_user"},
                format="json",
            )
        assert add_user_resp.status_code == status.HTTP_201_CREATED
        assert mock_sync_profile.call_count == 4  # noqa: PLR2004

    @patch("instagram.tasks.user.auto_update_user_profile.delay")
    @patch("instagram.models.post.fetch_post_detail")
    def test_archive_new_post_reuses_existing_user_case_insensitively(
        self,
        mock_fetch,
        mock_sync_profile,
    ):
        existing_user = InstagramUserFactory(username="Alice.Existing")
        mock_fetch.return_value = _saveapi_post_response(
            meta={"username": "alice.existing"},
        )

        _, archive_request = self._archive(
            {"url": "https://www.instagram.com/p/C_abc123/"},
        )

        assert archive_request.created is True
        post = Post.objects.get(id="4027001720088057574")
        assert post.user == existing_user
        mock_sync_profile.assert_not_called()

    @patch("instagram.models.post.fetch_post_detail")
    def test_archive_existing_post_by_shortcode_skips_saveapi(self, mock_fetch):
        shortcode = "C_abc123"
        media_id = shortcode_to_media_id(shortcode)
        assert media_id is not None
        existing_post = PostFactory(id=media_id)

        _, archive_request = self._archive(
            {"url": f"https://www.instagram.com/p/{shortcode}/"},
        )

        assert archive_request.status == PostArchiveRequest.STATUS_SUCCESS
        assert archive_request.created is False
        assert archive_request.post_id == existing_post.id
        mock_fetch.assert_not_called()

    @patch("instagram.models.post.fetch_post_detail")
    def test_archive_existing_post_via_share_url_without_author_meta(
        self,
        mock_fetch,
    ):
        existing_post = PostFactory(id="4027001720088057574", caption="keep-me")
        mock_fetch.return_value = _saveapi_post_response(
            meta={"username": None},
        )

        _, archive_request = self._archive(
            {"url": "https://www.instagram.com/share/BA12345678/"},
        )

        assert archive_request.created is False
        existing_post.refresh_from_db()
        assert existing_post.caption == "keep-me"

    @patch("instagram.models.post.fetch_post_detail")
    def test_saveapi_error_marks_request_failed(self, mock_fetch):
        mock_fetch.return_value = {"success": False, "error": {"code": "NOT_FOUND"}}

        response, archive_request = self._archive(
            {"url": "https://www.instagram.com/share/Token123/"},
        )

        assert response.status_code == status.HTTP_202_ACCEPTED
        assert archive_request.status == PostArchiveRequest.STATUS_FAILED
        assert archive_request.error_code == "NOT_FOUND"
        assert not Post.objects.exists()

    @patch("instagram.models.post.fetch_post_detail")
    def test_handles_extreme_published_at_and_nul_bytes(self, mock_fetch):
        mock_fetch.return_value = _saveapi_post_response(
            meta={
                "text": "hello\x00world",
                "published_at": 1e20,
            },
        )

        _, archive_request = self._archive(
            {"url": "https://www.instagram.com/p/C_abc123/"},
        )

        assert archive_request.status == PostArchiveRequest.STATUS_SUCCESS
        assert archive_request.post.caption == "helloworld"

    def test_daily_archive_quota_is_enforced_per_user(self):
        self._set_daily_limit(3)
        self._make_requests(2)
        self._make_requests(1, status=PostArchiveRequest.STATUS_PENDING, created=None)

        response, mock_delay = self._post(
            {"url": "https://www.instagram.com/p/QuotaOver/"},
        )
        assert response.status_code == status.HTTP_429_TOO_MANY_REQUESTS
        assert "limit of 3 post archives" in response.data["detail"]
        mock_delay.assert_not_called()
        rejected = PostArchiveRequest.objects.get(
            status=PostArchiveRequest.STATUS_REJECTED,
        )
        assert rejected.response_status_code == status.HTTP_429_TOO_MANY_REQUESTS
        assert rejected.url == "https://www.instagram.com/p/QuotaOver/"

        # Another authenticated user still has their own quota.
        other_client = APIClient()
        other_client.force_authenticate(user=UserFactory())
        other_resp, _ = self._post(
            {"url": "https://www.instagram.com/p/QuotaOther/"},
            client=other_client,
        )
        assert other_resp.status_code == status.HTTP_202_ACCEPTED

    def test_quota_ignores_old_failed_rejected_and_existing_post_requests(self):
        self._set_daily_limit(1)
        self._make_requests(1, status=PostArchiveRequest.STATUS_FAILED, created=None)
        self._make_requests(1, status=PostArchiveRequest.STATUS_REJECTED, created=None)
        self._make_requests(1, created=False)
        old = self._make_requests(1)[0]
        PostArchiveRequest.objects.filter(pk=old.pk).update(
            created_at=timezone.now() - timedelta(hours=25),
        )

        response, _ = self._post({"url": "https://www.instagram.com/p/QuotaOk/"})

        assert response.status_code == status.HTTP_202_ACCEPTED

    @patch("instagram.models.user.User.update_posts_from_api_async")
    @patch("instagram.models.user.fetch_user_profile")
    def test_update_profile_from_api_skips_posts_when_requested(
        self,
        mock_profile,
        mock_update_posts,
    ):
        user = InstagramUserFactory(
            username="sync_only_user",
            instagram_id="123456789",
        )
        mock_profile.return_value = {
            "success": True,
            "id": "123456789",
            "username": "sync_only_user",
            "full_name": "Synced Name",
        }

        with self.captureOnCommitCallbacks(execute=True):
            user.update_profile_from_api(update_posts=False)

        mock_update_posts.assert_not_called()

    def _raw_image_post_payload(self, **overrides):
        payload = {
            "source": "api_v1_media_info",
            "pk": "4035036114023448895",
            "shortcode": "Df_U_eYPYE_",
            "mediaType": "image",
            "takenAt": 1795719601,
            "takenAtIso": "2026-11-26T19:00:01.000Z",
            "caption": "Single image caption",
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
                    "mediaType": "image",
                    "width": 3072,
                    "height": 4096,
                    "imageUrl": "https://instagram.fdps8-1.fna.fbcdn.net/photo.jpg",
                },
            ],
        }
        payload.update(overrides)
        return payload

    @patch("instagram.signals.user.update_profile_picture_from_url.delay")
    @patch("instagram.models.post.fetch_post_detail")
    def test_archive_raw_single_image_saves_post(
        self,
        mock_fetch,
        mock_avatar_delay,
    ):
        _, archive_request = self._archive({"raw": self._raw_image_post_payload()})

        assert archive_request.created is True
        post = Post.objects.get(id="4035036114023448895")
        assert archive_request.post == post
        assert post.variant == Post.POST_VARIANT_NORMAL
        assert post.caption == "Single image caption"
        assert post.width == 3072  # noqa: PLR2004
        assert post.height == 4096  # noqa: PLR2004
        assert post.user.username == "kten001"
        media = PostMedia.objects.get(post=post)
        assert media.media_url == "https://instagram.fdps8-1.fna.fbcdn.net/photo.jpg"

        owner = InstagramUser.objects.get(username="kten001")
        assert owner.instagram_id == "41593085177"
        mock_avatar_delay.assert_called_once_with(str(owner.uuid))
        mock_fetch.assert_not_called()

    @patch("instagram.models.post.fetch_post_detail")
    def test_archive_raw_existing_post_is_not_overwritten(self, mock_fetch):
        existing = PostFactory(id="4035036114023448895", caption="keep-me")

        _, archive_request = self._archive(
            {"raw": self._raw_image_post_payload(caption="changed")},
        )

        assert archive_request.created is False
        assert archive_request.post_id == existing.id
        existing.refresh_from_db()
        assert existing.caption == "keep-me"
        mock_fetch.assert_not_called()

    def test_archive_raw_rejects_missing_owner_or_unsupported_media_type(self):
        missing_owner, _ = self._post({"raw": {"id": "123"}})
        assert missing_owner.status_code == status.HTTP_400_BAD_REQUEST
        assert "owner" in missing_owner.data["raw"]

        unsupported, _ = self._post(
            {"raw": self._raw_image_post_payload(mediaType="story")},
        )
        assert unsupported.status_code == status.HTTP_400_BAD_REQUEST
        assert "mediaType" in unsupported.data["raw"]
        assert not PostArchiveRequest.objects.exists()

    @patch("instagram.models.post.fetch_post_detail")
    def test_archive_raw_video_saves_post_and_handles_duplicate(self, mock_fetch):
        payload = {
            "source": "api_v1_media_info",
            "pk": "4028064564506286393",
            "mediaType": "video",
            "productType": "clips",
            "caption": "Video caption",
            "owner": {"id": "79648247182", "username": "spritecook.ai"},
            "media": [
                {
                    "index": 0,
                    "mediaType": "video",
                    "width": 1080,
                    "height": 1920,
                    "imageUrl": "https://instagram.fdps8-1.fna.fbcdn.net/cover.jpg",
                    "videoUrl": "https://instagram.fdps8-1.fna.fbcdn.net/video.mp4",
                },
            ],
        }

        _, archive_request = self._archive({"raw": payload})
        assert archive_request.created is True
        assert archive_request.post.variant == Post.POST_VARIANT_VIDEO
        media = PostMedia.objects.get(post_id="4028064564506286393")
        assert media.media_url == "https://instagram.fdps8-1.fna.fbcdn.net/video.mp4"
        assert media.thumbnail_url == (
            "https://instagram.fdps8-1.fna.fbcdn.net/cover.jpg"
        )

        _, duplicate = self._archive({"raw": payload})
        assert duplicate.created is False
        assert duplicate.post_id == "4028064564506286393"
        mock_fetch.assert_not_called()

    @patch("instagram.models.post.fetch_post_detail")
    def test_archive_raw_carousel_saves_ordered_media_and_handles_duplicate(
        self,
        mock_fetch,
    ):
        payload = {
            "source": "api_v1_media_info",
            "pk": "4038962894859887720",
            "mediaType": "carousel",
            "productType": "carousel_container",
            "caption": "Carousel caption",
            "owner": {"id": "45374573700", "username": "openai"},
            "media": [
                {
                    "index": 0,
                    "mediaType": "image",
                    "width": 1080,
                    "height": 1080,
                    "imageUrl": "https://instagram.fdps8-1.fna.fbcdn.net/slide0.jpg",
                },
                {
                    "index": 1,
                    "mediaType": "video",
                    "width": 1912,
                    "height": 1078,
                    "imageUrl": "https://instagram.fdps8-1.fna.fbcdn.net/cover1.jpg",
                    "videoUrl": "https://instagram.fdps8-1.fna.fbcdn.net/clip1.mp4",
                },
                {
                    "index": 2,
                    "mediaType": "video",
                    "width": 1912,
                    "height": 1078,
                    "imageUrl": "https://instagram.fdps8-1.fna.fbcdn.net/cover2.jpg",
                    "videoUrl": "https://instagram.fdps8-1.fna.fbcdn.net/clip2.mp4",
                },
            ],
        }

        _, archive_request = self._archive({"raw": payload})
        assert archive_request.post.variant == Post.POST_VARIANT_CAROUSEL
        media_urls = PostMedia.objects.filter(
            post_id="4038962894859887720",
        ).order_by("reference")
        assert [item.media_url for item in media_urls] == [
            "https://instagram.fdps8-1.fna.fbcdn.net/slide0.jpg",
            "https://instagram.fdps8-1.fna.fbcdn.net/clip1.mp4",
            "https://instagram.fdps8-1.fna.fbcdn.net/clip2.mp4",
        ]

        _, duplicate = self._archive({"raw": payload})
        assert duplicate.created is False
        mock_fetch.assert_not_called()

    @patch("instagram.models.post.fetch_post_detail")
    def test_archive_raw_unknown_media_type_and_composite_pk_succeeds(self, mock_fetch):
        payload = {
            "pk": "4035036114023448899_41593085177",
            "mediaType": "unknown",
            "owner": {"id": "41593085177", "username": "kten001"},
            "media": [
                {
                    "mediaType": "unknown",
                    "videoUrl": "https://instagram.fdps8-1.fna.fbcdn.net/clip.mp4",
                },
            ],
        }

        _, archive_request = self._archive({"raw": payload})
        assert archive_request.post_id == "4035036114023448899"
        assert archive_request.post.variant == Post.POST_VARIANT_VIDEO
        mock_fetch.assert_not_called()

    @patch("instagram.models.post.fetch_post_detail")
    def test_archive_blank_url_with_raw_saves_post(self, mock_fetch):
        _, archive_request = self._archive(
            {"url": "", "raw": self._raw_image_post_payload()},
        )

        assert archive_request.url == ""
        assert archive_request.post_id == "4035036114023448895"
        mock_fetch.assert_not_called()

    def test_empty_payload_returns_400(self):
        response, mock_delay = self._post({})

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        mock_delay.assert_not_called()

    @patch("instagram.models.post.fetch_post_detail")
    def test_archive_both_url_and_raw_prefers_raw_without_calling_saveapi(
        self,
        mock_fetch,
    ):
        _, archive_request = self._archive(
            {
                "url": "https://www.instagram.com/p/C_abc123/",
                "raw": self._raw_image_post_payload(),
            },
        )

        assert archive_request.post_id == "4035036114023448895"
        mock_fetch.assert_not_called()

    def test_raw_is_enforced_by_daily_archive_quota(self):
        self._set_daily_limit(3)
        self._make_requests(3)

        response, mock_delay = self._post({"raw": self._raw_image_post_payload()})

        assert response.status_code == status.HTTP_429_TOO_MANY_REQUESTS
        mock_delay.assert_not_called()

    def test_default_daily_archive_limit_is_1000_when_setting_row_missing(self):
        ArchiveSetting.objects.all().delete()
        PostArchiveRequest.objects.bulk_create(
            [
                PostArchiveRequest(
                    user=self.django_user,
                    status=PostArchiveRequest.STATUS_SUCCESS,
                    created=True,
                )
                for _ in range(1000)
            ],
        )

        response, mock_delay = self._post(
            {"url": "https://www.instagram.com/p/DefaultLimit/"},
        )

        assert response.status_code == status.HTTP_429_TOO_MANY_REQUESTS
        assert "limit of 1000 post archives" in response.data["detail"]
        mock_delay.assert_not_called()
        assert ArchiveSetting.objects.get().max_post_archives_per_day == 1000  # noqa: PLR2004

    def test_session_auth_post_does_not_attribute_archive_setting_history_to_user(self):
        session_client = Client()
        session_client.force_login(self.django_user)

        with patch.object(process_post_archive_request, "delay"):
            response = session_client.post(
                self.url,
                json.dumps({"url": "https://www.instagram.com/p/SessionAuth/"}),
                content_type="application/json",
            )

        assert response.status_code == status.HTTP_202_ACCEPTED
        assert not ArchiveSetting.history.filter(history_user=self.django_user).exists()

    def test_zero_limit_blocks_first_request_without_counting_archives(self):
        self._set_daily_limit(0)

        with patch.object(PostArchiveRequest, "count_recent_archives") as mock_count:
            response, mock_delay = self._post(
                {"url": "https://www.instagram.com/p/KillSwitch/"},
            )

        assert response.status_code == status.HTTP_429_TOO_MANY_REQUESTS
        assert "limit of 0 post archives" in response.data["detail"]
        mock_count.assert_not_called()
        mock_delay.assert_not_called()

    def test_raising_limit_unblocks_user_immediately(self):
        self._set_daily_limit(1)
        self._make_requests(1)

        blocked, _ = self._post({"url": "https://www.instagram.com/p/BlockedFirst/"})
        assert blocked.status_code == status.HTTP_429_TOO_MANY_REQUESTS

        self._set_daily_limit(2)

        unblocked, _ = self._post({"url": "https://www.instagram.com/p/NowAllowed/"})
        assert unblocked.status_code == status.HTTP_202_ACCEPTED

    @override_settings(SOLO_CACHE="default", SOLO_CACHE_TIMEOUT=60)
    def test_admin_limit_update_applies_immediately_with_solo_cache(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self._set_daily_limit(1)
        self._make_requests(1)

        blocked, _ = self._post({"url": "https://www.instagram.com/p/CachedBlock/"})
        assert blocked.status_code == status.HTTP_429_TOO_MANY_REQUESTS

        superuser = UserFactory(is_staff=True, is_superuser=True)
        admin_client = Client()
        admin_client.force_login(superuser)
        setting = ArchiveSetting.get_solo()
        change_url = reverse(
            "admin:settings_archivesetting_change",
            args=(setting.pk,),
        )
        admin_response = admin_client.post(
            change_url,
            data={"max_post_archives_per_day": "2"},
        )
        assert admin_response.status_code == status.HTTP_302_FOUND

        unblocked, _ = self._post({"url": "https://www.instagram.com/p/AfterAdmin/"})
        assert unblocked.status_code == status.HTTP_202_ACCEPTED

    def test_unauthenticated_raw_request_is_rejected(self):
        response, _ = self._post(
            {"raw": self._raw_image_post_payload()},
            client=APIClient(),
        )
        assert response.status_code == status.HTTP_403_FORBIDDEN

import contextlib
import hashlib
import logging
import math
import uuid
from datetime import UTC
from datetime import datetime
from urllib.parse import urlparse

import requests
from django.db import DatabaseError
from django.db import IntegrityError
from django.db import models
from django.db import transaction
from django.db.models import OuterRef
from django.db.models import Q
from django.db.models import Subquery
from django.utils import timezone
from simple_history.models import HistoricalRecords

from core.utils.saveapi import RETRYABLE_ERROR_CODES
from core.utils.saveapi import SaveAPIError
from core.utils.saveapi import fetch_post_detail
from core.utils.saveapi import fetch_user_profile
from core.utils.saveapi import fetch_user_stories as fetch_user_stories_from_saveapi
from instagram.constants import MAX_MEDIA_URL_LENGTH
from instagram.constants import PROFILE_DUPLICATE_ACCOUNT
from instagram.constants import PROFILE_ID_MISMATCH
from instagram.misc import get_user_profile_picture_upload_location
from instagram.models.mixins import ViewCountMixin
from instagram.utils import strip_nul_bytes

logger = logging.getLogger(__name__)


def annotate_owner(queryset):
    """Annotate a User queryset with owner_id.

    The owner is the history user of the earliest creation history row. It is
    None when that row has no history user.
    """
    first_creation = (
        User.history.model.objects.filter(uuid=OuterRef("pk"), history_type="+")
        .order_by("history_date", "history_id")
        .values("history_user_id")[:1]
    )
    return queryset.annotate(owner_id=Subquery(first_creation))


class GetUserPostMixIn:
    """Mixin class to add post-related functionality to User model."""

    def get_post_urls(self):
        """Return the url, id and shortcode of each post in recent_posts.

        recent_posts comes from the SaveAPI profile response stored in
        raw_api_data. A missing key comes back as None.

        Returns:
            list[dict]: one dict per post with url, id and shortcode keys
        """
        raw = self.raw_api_data
        recent_posts = raw.get("recent_posts") if isinstance(raw, dict) else None
        if not isinstance(recent_posts, list):
            return []
        return [
            {
                "url": post.get("url"),
                "id": post.get("id"),
                "shortcode": post.get("shortcode"),
            }
            for post in recent_posts
            if isinstance(post, dict)
        ]

    def fetch_post_details(self):
        """Fetch full post details from SaveAPI for unsaved posts in get_post_urls().

        Posts whose id already exists in the database are skipped before calling
        SaveAPI. Each fetched post costs one SaveAPI request. A post that fails
        (an error response, a timeout or a 5xx) is logged and skipped, not
        retried, so one bad post doesn't lose the rest. Rate limits are raised
        so the caller can back off and try again later.

        Responses are yielded one at a time, so a caller can save each post
        before the next request. A rate limit then keeps the posts already
        paid for.

        Yields:
            dict: SaveAPI response for each post that was fetched

        Raises:
            SaveAPIError: if SaveAPI rate limits the request
        """
        from .post import Post  # noqa: PLC0415

        for post in self.get_post_urls():
            url = post["url"]
            if not url:
                continue
            post_id = post.get("id")
            if (
                isinstance(post_id, (str, int))
                and not isinstance(post_id, bool)
                and str(post_id) != ""
                and Post.objects.filter(id=str(post_id)).exists()
            ):
                continue
            try:
                response = fetch_post_detail(url)
                if not isinstance(response, dict):
                    logger.warning(
                        "Skipping post %s of user %s: response is not an object",
                        url,
                        self.username,
                    )
                    continue
                if not response.get("success"):
                    error = response.get("error") or {}
                    code = error.get("code") or "UNKNOWN"
                    raise SaveAPIError(  # noqa: TRY301
                        code,
                        error.get("message") or "no error message",
                        retryable=code in RETRYABLE_ERROR_CODES,
                    )
            except SaveAPIError as e:
                if e.is_rate_limited:
                    raise
                logger.warning("Skipping post %s of user %s: %s", url, self.username, e)
                continue
            except requests.RequestException as e:
                logger.warning("Skipping post %s of user %s: %s", url, self.username, e)
                continue
            yield response

    @staticmethod
    def _get_post_type(response):
        """Return the Post variant constant for a SaveAPI post response.

        Args:
            response (dict): SaveAPI /v1/download response

        Returns:
            str: Post.POST_VARIANT_CAROUSEL, Post.POST_VARIANT_VIDEO or
            Post.POST_VARIANT_NORMAL

        Raises:
            ValueError: if the response type is missing or unknown
        """
        from .post import Post  # noqa: PLC0415

        post_type = response.get("type") if isinstance(response, dict) else None
        variants = {
            "album": Post.POST_VARIANT_CAROUSEL,
            "video": Post.POST_VARIANT_VIDEO,
            "image": Post.POST_VARIANT_NORMAL,
        }
        if not isinstance(post_type, str) or post_type not in variants:
            msg = f"Unknown post type: {post_type!r}"
            raise ValueError(msg)
        return variants[post_type]

    def _save_post_from_saveapi(self, response):
        """Save one SaveAPI post detail response and return (post, created)."""
        from .post import Post  # noqa: PLC0415

        raw_id = response.get("video_id")
        if (
            isinstance(raw_id, bool)
            or not isinstance(raw_id, (str, int))
            or not str(raw_id).strip()
        ):
            logger.warning(
                "Skipping post of user %s: response has no video_id",
                self.username,
            )
            return None, False

        post_id = str(raw_id).strip()
        raw_meta = response.get("meta")
        meta = raw_meta if isinstance(raw_meta, dict) else {}
        raw_text = meta.get("text")
        caption = raw_text.replace("\x00", "") if isinstance(raw_text, str) else ""

        # meta.thumbnail is sometimes the video URL, so use the first media.
        medias = response.get("medias")
        first_media = medias[0] if isinstance(medias, list) and medias else {}
        raw_thumb = first_media.get("url") if isinstance(first_media, dict) else None
        thumbnail_url = (
            raw_thumb
            if isinstance(raw_thumb, str) and len(raw_thumb) <= MAX_MEDIA_URL_LENGTH
            else ""
        )
        defaults = {
            "user": self,
            "variant": self._get_post_type(response),
            "caption": caption,
            "thumbnail_url": thumbnail_url,
            # credits is billing data, not post data.
            "raw_data": strip_nul_bytes(
                {key: value for key, value in response.items() if key != "credits"},
            ),
        }
        published_at = meta.get("published_at")
        if (
            isinstance(published_at, (int, float))
            and not isinstance(published_at, bool)
            and math.isfinite(published_at)
        ):
            with contextlib.suppress(OverflowError, OSError, ValueError):
                defaults["post_created_at"] = datetime.fromtimestamp(
                    published_at,
                    tz=UTC,
                )

        with transaction.atomic():
            post, created = Post.objects.get_or_create(
                id=post_id,
                defaults=defaults,
            )
            if created:
                post.create_media()
        return post, created

    def save_post_from_saveapi(self, response):
        """Save one SaveAPI post detail response as a Post owned by this user.

        The Post id is the response's video_id, which is the Instagram media
        pk. A post that already exists is left as it is: raw_data holds signed
        CDN URLs that change on every fetch, so re-saving would only add
        history rows. That also keeps the first owner of a collab post.

        thumbnail_url is the URL of the first media item, image or video.
        Post.download_thumbnail cuts a frame when it is a video.

        A new post and its PostMedia rows are saved in one transaction, so a
        failure leaves neither behind.

        Args:
            response (dict): SaveAPI /v1/download response from
                fetch_post_details()

        Returns:
            Post | None: the new or existing post, or None if the response
            has no video_id

        Raises:
            ValueError: if the response has an unknown post type
            DatabaseError: if the post or its media cannot be saved
        """
        post, _ = self._save_post_from_saveapi(response)
        return post

    def update_posts_from_api(self):
        """Fetch and save each post in recent_posts from the API.

        Posts with an unknown type, or that fail to save, are logged and
        skipped so one bad item does not block the rest. Rate limits from
        fetch_post_details() propagate so the caller can back off.

        Returns:
            list[Post]: posts from the response, new and existing

        Raises:
            SaveAPIError: if the API rate limits the request
        """
        saved_posts = []
        for response in self.fetch_post_details():
            try:
                post = self.save_post_from_saveapi(response)
            except (ValueError, DatabaseError) as e:
                logger.warning(
                    "Skipping post %s of user %s: %s",
                    response.get("video_id"),
                    self.username,
                    e,
                )
                continue
            if post is not None:
                saved_posts.append(post)
        return saved_posts

    def update_posts_from_api_async(self):
        """Queue a background task that updates user posts from the API.

        Returns:
            AsyncResult: the queued task
        """
        from instagram.tasks import update_user_posts_from_api  # noqa: PLC0415

        logger.info("Queuing post update task for user %s", self.username)
        return update_user_posts_from_api.delay(self.uuid)


class GetUserStoryMixIn:
    """Mixin class to add story-related functionality to User model."""

    @staticmethod
    def _get_story_id_from_media_url(media_url):
        """Build a story ID from the SHA-1 of the media URL path.

        The query string is left out because its signatures change on every
        request.

        Args:
            media_url (str): story media URL from SaveAPI

        Returns:
            str: hex SHA-1 digest of the URL path
        """
        return hashlib.sha1(urlparse(media_url).path.encode()).hexdigest()  # noqa: S324

    def update_stories_from_saveapi(self):
        """Update user stories from SaveAPI and record the run in UserUpdateStoryLog.

        SaveAPI does not return story IDs or timestamps. The story ID is a SHA-1
        of the media URL path (the query string holds signatures that change on
        every request), and story_created_at is the fetch time. Image items use
        the media URL as the thumbnail. Video items have no thumbnail; one is
        generated from the video after it is stored.

        Returns:
            list[Story]: stories from the response, new and existing

        Raises:
            SaveAPIError: if SaveAPI returns an error
        """
        # Import here to avoid circular imports
        from .story import Story  # noqa: PLC0415
        from .story import UserUpdateStoryLog  # noqa: PLC0415

        log_entry = UserUpdateStoryLog.objects.create(
            user=self,
            status=UserUpdateStoryLog.STATUS_IN_PROGRESS,
            message="Started story update from SaveAPI",
        )

        try:
            response = fetch_user_stories_from_saveapi(self.username)

            if not response.get("success"):
                error = response.get("error") or {}
                code = error.get("code") or "UNKNOWN"
                error_exc = SaveAPIError(
                    code,
                    error.get("message") or "no error message",
                    retryable=code in RETRYABLE_ERROR_CODES,
                )
                msg = f"Error fetching stories for user {self.username}. {error_exc}"
                logger.error(msg)

                log_entry.status = UserUpdateStoryLog.STATUS_FAILED
                log_entry.message = msg
                log_entry.save()

                raise error_exc  # noqa: TRY301

            updated_stories = []
            fetched_at = timezone.now()

            for media in response.get("medias") or []:
                media_url = media.get("url")
                if not media_url:
                    continue

                is_image = media.get("type") == "image"  # image or video
                story, _ = Story.objects.only(
                    "story_id",
                    "user_id",
                    "thumbnail_url",
                    "media_url",
                    "story_created_at",
                ).get_or_create(
                    story_id=self._get_story_id_from_media_url(media_url),
                    defaults={
                        "user": self,
                        "thumbnail_url": media_url if is_image else "",
                        "media_url": media_url,
                        "story_created_at": fetched_at,
                        "raw_api_data": media,
                    },
                )
                updated_stories.append(story)

            log_entry.status = UserUpdateStoryLog.STATUS_COMPLETED
            log_entry.message = (
                f"Successfully updated {len(updated_stories)} stories from SaveAPI"
            )
            log_entry.save()

            logger.info(
                "Successfully updated %d stories from SaveAPI for user %s",
                len(updated_stories),
                self.username,
            )
            return updated_stories  # noqa: TRY300

        except Exception as e:
            if log_entry.status == UserUpdateStoryLog.STATUS_IN_PROGRESS:
                log_entry.status = UserUpdateStoryLog.STATUS_FAILED
                log_entry.message = str(e)
                log_entry.save()

            logger.exception(
                "Failed to update stories from SaveAPI for user %s: %s",
                self.username,
                e,  # noqa: TRY401
            )
            raise

    def update_stories_from_saveapi_async(self):
        """Queue a background task that updates user stories from SaveAPI.

        Returns:
            AsyncResult: the queued task
        """
        from instagram.tasks import update_user_stories_from_saveapi  # noqa: PLC0415

        logger.info("Queuing SaveAPI story update task for user %s", self.username)
        return update_user_stories_from_saveapi.delay(self.uuid)


class User(GetUserPostMixIn, GetUserStoryMixIn, ViewCountMixin):
    uuid = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    instagram_id = models.CharField(max_length=50, unique=True, blank=True, null=True)
    username = models.CharField(max_length=150, unique=True)
    full_name = models.CharField(max_length=150, blank=True)
    profile_picture = models.ImageField(
        upload_to=get_user_profile_picture_upload_location,
        blank=True,
        null=True,
        max_length=512,
    )
    original_profile_picture_url = models.URLField(
        max_length=2500,
        blank=True,
        help_text="The original profile picture URL from Instagram",
    )
    biography = models.TextField(blank=True)
    is_private = models.BooleanField(default=False)
    is_verified = models.BooleanField(default=False)
    media_count = models.PositiveIntegerField(default=0)
    follower_count = models.PositiveIntegerField(default=0)
    following_count = models.PositiveIntegerField(default=0)
    raw_api_data = models.JSONField(blank=True, null=True)

    allow_auto_update_stories = models.BooleanField(default=False)
    allow_auto_update_profile = models.BooleanField(default=False)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    api_updated_at = models.DateTimeField(
        verbose_name="Updated From API",
        blank=True,
        null=True,
    )
    history = HistoricalRecords()

    class Meta:
        indexes = [models.Index(fields=["created_at"], name="user_created_at_idx")]

    def __str__(self):
        return self.username

    def delete(self, *args, **kwargs):
        """Delete the user instance and clean up all historical records."""
        # Delete all historical records for this user
        self.history.all().delete()

        # Call the parent delete method
        return super().delete(*args, **kwargs)

    def _extract_api_data_from_saveapi(self, data):
        """Copy profile fields from a SaveAPI profile response onto this user."""
        if not data:
            return

        instagram_id = data.get("id")
        self.instagram_id = str(instagram_id) if instagram_id else self.instagram_id
        self.username = data.get("username") or self.username
        self.full_name = data.get("full_name") or ""
        self.original_profile_picture_url = (
            data.get("profile_pic_url_hd") or data.get("profile_pic_url") or ""
        )
        self.biography = data.get("biography") or ""
        self.is_private = bool(data.get("is_private"))
        self.is_verified = bool(data.get("is_verified"))
        self.media_count = data.get("posts") or 0
        self.follower_count = data.get("followers") or 0
        self.following_count = data.get("following") or 0

    def _check_profile_conflicts(self, data):
        """Raise SaveAPIError if saving this profile would clash with stored data.

        SaveAPI looks profiles up by username only. When a username now belongs
        to a different account, the returned id won't match the stored one, and
        saving it would overwrite the old account's record. A returned id or
        username already used by another row would break the unique constraints.
        """
        instagram_id = str(data["id"]) if data.get("id") else None
        username = data.get("username")

        if self.instagram_id and instagram_id and instagram_id != self.instagram_id:
            msg = (
                f"username {self.username} now belongs to Instagram id "
                f"{instagram_id}, not {self.instagram_id}"
            )
            raise SaveAPIError(PROFILE_ID_MISMATCH, msg)

        others = User.objects.exclude(pk=self.pk)
        if instagram_id and others.filter(instagram_id=instagram_id).exists():
            msg = f"Instagram id {instagram_id} is already stored on another user"
            raise SaveAPIError(PROFILE_DUPLICATE_ACCOUNT, msg)
        if (
            username
            and username != self.username
            and others.filter(username=username).exists()
        ):
            msg = f"username {username} is already stored on another user"
            raise SaveAPIError(PROFILE_DUPLICATE_ACCOUNT, msg)

    def update_profile_from_api(self, *, update_posts=True):
        """Update the user profile from SaveAPI, looked up by username."""
        response = fetch_user_profile(self.username)

        if not response.get("success"):
            error = response.get("error") or {}
            code = error.get("code") or "UNKNOWN"
            error_exc = SaveAPIError(
                code,
                error.get("message") or "no error message",
                retryable=code in RETRYABLE_ERROR_CODES,
            )
            logger.error(
                "Error fetching profile for user %s. %s",
                self.username,
                error_exc,
            )
            raise error_exc

        self._check_profile_conflicts(response)

        # credits is billing data, not profile data.
        self.raw_api_data = {
            key: value for key, value in response.items() if key != "credits"
        }
        self._extract_api_data_from_saveapi(response)
        self.api_updated_at = timezone.now()
        self.save()

        if update_posts:
            # Queue a background task to update posts after the profile commits.
            transaction.on_commit(self.update_posts_from_api_async)

    @classmethod
    def get_or_create_from_raw(cls, raw_data, archived_by=None):
        """Return an existing user or create one from validated raw post data.

        Args:
            raw_data (dict): Validated raw post payload from CreatePostSerializer.
            archived_by: Django user recorded as the history user of the creation
                row, which makes it the account owner. May be None.

        Returns:
            tuple: (User, created) where created is True when a new row was saved.
        """
        owner = raw_data["owner"]
        instagram_id = (owner.get("id") or "").strip() or None
        username = owner["username"].strip()
        lookup = Q(username__iexact=username)
        if instagram_id:
            lookup |= Q(instagram_id=instagram_id)

        existing = cls.objects.filter(lookup).order_by("created_at").first()
        if existing is not None:
            return cls._sync_is_private(existing, owner), False

        user = cls(
            instagram_id=instagram_id,
            username=username,
            full_name=owner.get("fullName") or "",
            is_private=bool(owner.get("isPrivate")),
            is_verified=bool(owner.get("isVerified")),
            original_profile_picture_url=owner.get("profilePicUrl") or "",
        )
        # The archiving user becomes the account owner (first history row).
        # The "archive" reason keeps it out of the daily add-user quota.
        user._history_user = archived_by  # type: ignore[attr-defined]
        user._change_reason = "archive"
        try:
            with transaction.atomic():
                user.save()
        except IntegrityError:
            existing = cls.objects.filter(lookup).order_by("created_at").first()
            if existing is not None:
                return cls._sync_is_private(existing, owner), False
            raise
        return user, True

    @staticmethod
    def _sync_is_private(user, owner):
        """Copy isPrivate from the payload onto an existing row when it is present."""
        value = owner.get("isPrivate")
        if isinstance(value, bool) and user.is_private != value:
            user.is_private = value
            user._history_user = None  # type: ignore[attr-defined]  # noqa: SLF001
            user.save(update_fields=["is_private", "updated_at"])
        return user

    def can_view_private_content(self, viewer):
        """Return True when viewer may see media of this account.

        Public accounts are open to everyone. Private ones are open to staff and
        to the account owner: the history user of its first (creation) history row.
        No owner means staff only.
        """
        if not self.is_private:
            return True
        if viewer is None or not getattr(viewer, "is_authenticated", False):
            return False
        if viewer.is_staff:
            return True
        # Use the annotated value when the queryset went through annotate_owner().
        if "owner_id" in self.__dict__:
            owner_id = self.__dict__["owner_id"]
        else:
            owner_id = (
                annotate_owner(User.objects.filter(pk=self.pk))
                .values_list("owner_id", flat=True)
                .first()
            )
        return owner_id is not None and viewer.pk == owner_id

import ipaddress
import json

import requests
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import DatabaseError
from django.db import models
from django.db.models import Q
from rest_framework import status as drf_status

from core.utils.saveapi import SaveAPIError
from core.utils.view_tracking import get_client_ip
from instagram.models import Post
from instagram.models import Story

MAX_PAYLOAD_LENGTH = 64 * 1024
MAX_URL_LENGTH = 2048


class ArchiveRequest(models.Model):
    """Fields and helpers shared by the post and story archive request logs."""

    STATUS_REJECTED = "rejected"
    STATUS_PENDING = "pending"
    STATUS_PROCESSING = "processing"
    STATUS_SUCCESS = "success"
    STATUS_FAILED = "failed"

    STATUS_CHOICES = [
        (STATUS_REJECTED, "Rejected"),
        (STATUS_PENDING, "Pending"),
        (STATUS_PROCESSING, "Processing"),
        (STATUS_SUCCESS, "Success"),
        (STATUS_FAILED, "Failed"),
    ]

    payload = models.TextField(blank=True)
    url = models.CharField(max_length=MAX_URL_LENGTH, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default=STATUS_PENDING,
    )
    response_status_code = models.PositiveSmallIntegerField(null=True, blank=True)
    created = models.BooleanField(null=True, blank=True)
    error_code = models.CharField(max_length=50, blank=True)
    error_message = models.TextField(blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True
        ordering = ["-created_at"]

    def __str__(self):
        return f"{str(self._meta.verbose_name).capitalize()} {self.pk} - {self.status}"

    @staticmethod
    def url_from(data):
        """Return the URL to log for a request.

        Args:
            data (dict): serializer validated_data

        Returns:
            str: URL, or an empty string
        """
        raise NotImplementedError

    @classmethod
    def log(cls, request, data, *, status, response_status_code):
        """Save a row for a validated archive request.

        Args:
            request (rest_framework.request.Request): the incoming request
            data (dict): serializer validated_data
            status (str): one of the STATUS_* values
            response_status_code (int): HTTP status sent back to the client

        Returns:
            PostArchiveRequest: the saved row
        """
        client_ip = get_client_ip(request)
        ip_address: str | None = client_ip
        try:
            ipaddress.ip_address(client_ip)
        except ValueError:
            # The left-most X-Forwarded-For entry is client controlled.
            ip_address = None

        # user is declared on each concrete child.
        return cls._default_manager.create(  # type: ignore[misc]
            user=request.user,
            # ASCII-only JSON, so NUL bytes and lone surrogates can't break the insert.
            payload=json.dumps(request.data, default=str)[:MAX_PAYLOAD_LENGTH],
            url=cls.url_from(data),
            ip_address=ip_address,
            status=status,
            response_status_code=response_status_code,
        )

    @classmethod
    def count_recent_archives(cls, user, since):
        """Count the user's requests since a time that use up the daily quota.

        Queued and running requests count, and so do finished ones that saved a
        new post or story. Rejected, failed and already-archived requests don't.

        Args:
            user (core.users.models.User): the requesting user
            since (datetime): start of the window

        Returns:
            int: number of matching requests
        """
        return cls._default_manager.filter(  # type: ignore[misc]
            Q(status__in=[cls.STATUS_PENDING, cls.STATUS_PROCESSING])
            | Q(status=cls.STATUS_SUCCESS, created=True),
            user=user,
            created_at__gte=since,
        ).count()

    def set_status(self, status):
        """Save a new status, for example pending again before a retry.

        Args:
            status (str): one of the STATUS_* values
        """
        self.status = status
        self.save(update_fields=["status", "updated_at"])

    def mark_failed(self, exc, *, error_code=None):
        """Mark the row as failed and record the error.

        Args:
            exc (Exception): the error that stopped processing
            error_code (str or None): code to store instead of the mapped one
        """
        self.status = self.STATUS_FAILED
        self.error_code = error_code or error_code_for(exc)
        self.error_message = str(exc)
        self.save(update_fields=["status", "error_code", "error_message", "updated_at"])


class PostArchiveRequest(ArchiveRequest):
    """One POST /instagram/posts/ request that passed validation."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="post_archive_requests",
    )
    post = models.ForeignKey(
        "instagram.Post",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="archive_requests",
    )

    class Meta(ArchiveRequest.Meta):
        verbose_name = "Post Archive Request"
        verbose_name_plural = "Post Archive Requests"
        indexes = [
            models.Index(fields=["user", "-created_at"]),
            models.Index(fields=["status"]),
        ]

    @staticmethod
    def url_from(data):
        return data.get("url") or ""

    def process(self, data):
        """Archive the post and mark the row as success.

        Args:
            data (dict): CreatePostSerializer validated_data, with url or raw
        """
        raw = data.get("raw")
        if raw is not None:
            post, created = Post.archive_from_instagram_raw(raw, archived_by=self.user)
        else:
            post, created = Post.archive_from_url(data["url"], archived_by=self.user)

        self.post = post
        self.created = created
        self.status = self.STATUS_SUCCESS
        self.save(update_fields=["post", "created", "status", "updated_at"])


class StoryArchiveRequest(ArchiveRequest):
    """One POST /instagram/stories/ request that passed validation."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="story_archive_requests",
    )
    story = models.ForeignKey(
        "instagram.Story",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="archive_requests",
    )

    class Meta(ArchiveRequest.Meta):
        verbose_name = "Story Archive Request"
        verbose_name_plural = "Story Archive Requests"
        indexes = [
            models.Index(fields=["user", "-created_at"]),
            models.Index(fields=["status"]),
        ]

    @staticmethod
    def url_from(data):
        url = data["raw"].get("url")
        return url[:MAX_URL_LENGTH] if isinstance(url, str) else ""

    def process(self, data):
        """Archive the story and mark the row as success.

        Args:
            data (dict): CreateStorySerializer validated_data
        """
        story, created = Story.archive_from_instagram_raw(
            data["raw"],
            archived_by=self.user,
        )
        self.story = story
        self.created = created
        self.status = self.STATUS_SUCCESS
        self.save(update_fields=["story", "created", "status", "updated_at"])


def error_code_for(exc):  # noqa: PLR0911
    """Map an archive error to a short code for the admin.

    Args:
        exc (Exception): error raised while archiving

    Returns:
        str: error code
    """
    if isinstance(exc, ImproperlyConfigured):
        return "NOT_CONFIGURED"
    if isinstance(exc, SaveAPIError):
        if exc.is_rate_limited:
            return "RATE_LIMITED"
        if exc.status_code == drf_status.HTTP_404_NOT_FOUND or exc.code == "NOT_FOUND":
            return "NOT_FOUND"
        if exc.status_code in (
            drf_status.HTTP_400_BAD_REQUEST,
            drf_status.HTTP_422_UNPROCESSABLE_ENTITY,
        ) or exc.code in ("INVALID_URL", "UNSUPPORTED_URL"):
            return "INVALID_URL"
        return "UPSTREAM_ERROR"
    if isinstance(exc, requests.Timeout):
        return "UPSTREAM_TIMEOUT"
    if isinstance(exc, requests.RequestException):
        return "UPSTREAM_ERROR"
    if isinstance(exc, (AttributeError, TypeError, ValueError, DatabaseError)):
        return "INVALID_RESPONSE"
    return "UNEXPECTED_ERROR"

from django.test import TestCase
from django.urls import reverse
from rest_framework import status

from archive_requests.models import PostArchiveRequest
from archive_requests.models import StoryArchiveRequest
from core.users.tests.factories import UserFactory


class PostArchiveRequestAdminTest(TestCase):
    def setUp(self):
        admin_user = UserFactory(is_staff=True, is_superuser=True)
        self.client.force_login(admin_user)
        self.archive_request = PostArchiveRequest.objects.create(
            user=UserFactory(),
            status=PostArchiveRequest.STATUS_FAILED,
            url="https://www.instagram.com/p/C_abc123/",
            error_code="NOT_FOUND",
        )

    def test_changelist_and_change_page_load(self):
        changelist = self.client.get(
            reverse("admin:archive_requests_postarchiverequest_changelist"),
        )
        change = self.client.get(
            reverse(
                "admin:archive_requests_postarchiverequest_change",
                args=(self.archive_request.pk,),
            ),
        )

        assert changelist.status_code == status.HTTP_200_OK
        assert change.status_code == status.HTTP_200_OK


class StoryArchiveRequestAdminTest(TestCase):
    def setUp(self):
        admin_user = UserFactory(is_staff=True, is_superuser=True)
        self.client.force_login(admin_user)
        self.archive_request = StoryArchiveRequest.objects.create(
            user=UserFactory(),
            status=StoryArchiveRequest.STATUS_FAILED,
            url="https://www.instagram.com/stories/alice/123/",
            error_code="INVALID_RESPONSE",
        )

    def test_changelist_and_change_page_load(self):
        changelist = self.client.get(
            reverse("admin:archive_requests_storyarchiverequest_changelist"),
        )
        change = self.client.get(
            reverse(
                "admin:archive_requests_storyarchiverequest_change",
                args=(self.archive_request.pk,),
            ),
        )

        assert changelist.status_code == status.HTTP_200_OK
        assert change.status_code == status.HTTP_200_OK
        assert b"INVALID_RESPONSE" in change.content

    def test_add_is_not_allowed(self):
        response = self.client.get(
            reverse("admin:archive_requests_storyarchiverequest_add"),
        )
        assert response.status_code == status.HTTP_403_FORBIDDEN

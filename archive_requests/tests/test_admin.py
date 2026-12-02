from django.test import TestCase
from django.urls import reverse
from rest_framework import status

from archive_requests.models import PostArchiveRequest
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

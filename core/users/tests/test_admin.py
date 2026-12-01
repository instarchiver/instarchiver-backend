from django.test import TestCase
from django.urls import reverse
from rest_framework.authtoken.models import Token

from core.users.tests.factories import UserFactory


class TestTokenAdmin(TestCase):
    """Tests for the DRF authtoken admin pages."""

    def setUp(self):
        self.superuser = UserFactory(is_staff=True, is_superuser=True)
        self.client.force_login(self.superuser)

    def test_token_changelist_and_sidebar_link_render(self):
        response = self.client.get(reverse("admin:authtoken_tokenproxy_changelist"))

        assert response.status_code == 200  # noqa: PLR2004
        assert b"Auth Tokens" in response.content

    def test_token_add_view_and_create_token(self):
        target_user = UserFactory()
        add_url = reverse("admin:authtoken_tokenproxy_add")

        get_response = self.client.get(add_url)
        assert get_response.status_code == 200  # noqa: PLR2004

        post_response = self.client.post(add_url, {"user": target_user.pk})
        assert post_response.status_code == 302  # noqa: PLR2004
        assert Token.objects.filter(user=target_user).exists()

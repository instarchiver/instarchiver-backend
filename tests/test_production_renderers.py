"""Tests for JSON-only DRF renderer configuration in production."""

import json
import os
import subprocess
import sys
import textwrap
from http import HTTPStatus
from unittest.mock import patch

from django.test import TestCase
from django.urls import URLPattern
from django.urls import URLResolver
from django.urls import get_resolver
from drf_spectacular.views import SpectacularSwaggerView
from rest_framework.renderers import BrowsableAPIRenderer
from rest_framework.renderers import JSONRenderer
from rest_framework.settings import api_settings
from rest_framework.test import APIClient
from rest_framework.views import APIView

BROWSER_ACCEPT_HEADER = (
    "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
)


def _iter_mounted_api_views(patterns=None):
    """Yield unique DRF APIView classes mounted in the root URL configuration."""
    if patterns is None:
        patterns = get_resolver().url_patterns

    seen: set[type[APIView]] = set()
    for entry in patterns:
        if isinstance(entry, URLResolver):
            for view_class in _iter_mounted_api_views(entry.url_patterns):
                if view_class not in seen:
                    seen.add(view_class)
                    yield view_class
        elif isinstance(entry, URLPattern):
            view_class = getattr(entry.callback, "view_class", None)
            if (
                isinstance(view_class, type)
                and issubclass(view_class, APIView)
                and view_class not in seen
            ):
                seen.add(view_class)
                yield view_class


class ProductionRendererSettingsTest(TestCase):
    """Verify production DRF renderer configuration boots without side effects."""

    def test_production_settings_boot_sets_json_only_renderer(self):
        """Boot config.settings.production and verify JSONRenderer-only DRF setup."""
        script = textwrap.dedent(
            """
            import django
            django.setup()
            from django.conf import settings
            from rest_framework.renderers import JSONRenderer
            from rest_framework.views import APIView
            from config.settings import base as base_settings
            assert settings.REST_FRAMEWORK["DEFAULT_RENDERER_CLASSES"] == (
                "rest_framework.renderers.JSONRenderer",
            )
            for key, value in base_settings.REST_FRAMEWORK.items():
                assert settings.REST_FRAMEWORK[key] == value
            assert "DEFAULT_RENDERER_CLASSES" not in base_settings.REST_FRAMEWORK
            assert APIView.renderer_classes == [JSONRenderer]
            """,
        )
        env = {
            **os.environ,
            "DJANGO_SETTINGS_MODULE": "config.settings.production",
            "DJANGO_SECRET_KEY": "test-secret-key",
            "DJANGO_ADMIN_URL": "admin/",
            "MAILGUN_API_KEY": "test-mailgun-key",
            "MAILGUN_DOMAIN": "example.com",
            "SENTRY_DSN": "",
            "DATABASE_URL": "postgres://user:pass@localhost:5432/db",
        }

        result = subprocess.run(  # noqa: S603
            [sys.executable, "-c", script],
            env=env,
            check=False,
            capture_output=True,
            text=True,
        )

        assert result.returncode == 0, result.stderr

    def test_test_environment_keeps_browsable_api_renderer(self):
        """Keep BrowsableAPIRenderer enabled outside production."""
        assert BrowsableAPIRenderer in api_settings.DEFAULT_RENDERER_CLASSES


class MountedAPIViewsRendererAuditTest(TestCase):
    """Audit all mounted DRF views for HTML/template renderers."""

    def test_mounted_api_views_do_not_expose_html_renderers_in_production(self):
        """Every mounted APIView except Swagger UI must avoid text/html renderers."""
        audited_views: list[type[APIView]] = []

        with patch.object(APIView, "renderer_classes", [JSONRenderer]):
            for view_class in _iter_mounted_api_views():
                if issubclass(view_class, SpectacularSwaggerView):
                    continue
                audited_views.append(view_class)
                renderers = view_class().get_renderers()
                html_renderers = [
                    renderer
                    for renderer in renderers
                    if renderer.media_type == "text/html"
                ]
                assert not html_renderers, (
                    f"{view_class.__name__} exposes HTML renderers: {html_renderers}"
                )

        assert audited_views


class ProductionJSONOnlyBehaviorTest(TestCase):
    """Verify HTTP responses under JSONRenderer-only production behavior."""

    def setUp(self):
        """Create an API client for renderer behavior tests."""
        self.client = APIClient()

    def _assert_json_without_template(self, response, expected_status: HTTPStatus):
        assert response.status_code == expected_status
        assert response["Content-Type"].startswith("application/json")
        assert response.templates == []
        return json.loads(response.content)

    def test_browser_accept_header_returns_json_on_public_endpoint(self):
        """Return JSON instead of Browsable API HTML for browser Accept headers."""
        with patch.object(APIView, "renderer_classes", [JSONRenderer]):
            response = self.client.get(
                "/settings/frontend/",
                headers={"accept": BROWSER_ACCEPT_HEADER},
            )

        payload = self._assert_json_without_template(response, HTTPStatus.OK)
        assert "allow_add_user" in payload

    def test_wildcard_missing_and_json_format_requests_return_json(self):
        """Return JSON for wildcard Accept, missing Accept, and json format queries."""
        with patch.object(APIView, "renderer_classes", [JSONRenderer]):
            wildcard = self.client.get("/settings/frontend/", headers={"accept": "*/*"})
            missing_accept = self.client.get("/settings/frontend/")
            format_json = self.client.get("/settings/frontend/?format=json")
            empty_format = self.client.get("/settings/frontend/?format=")

        for response in (wildcard, missing_accept, format_json, empty_format):
            self._assert_json_without_template(response, HTTPStatus.OK)

    def test_unauthenticated_protected_endpoint_returns_json_403(self):
        """Return JSON 403 rather than HTML when unauthenticated."""
        with patch.object(APIView, "renderer_classes", [JSONRenderer]):
            response = self.client.get(
                "/authentication/me/",
                headers={"accept": BROWSER_ACCEPT_HEADER},
            )

        payload = self._assert_json_without_template(response, HTTPStatus.FORBIDDEN)
        assert "detail" in payload

    def test_strict_non_json_accept_headers_return_json_406(self):
        """Return JSON 406 without templates when the client accepts no JSON."""
        headers = [
            "text/html",
            "",
            "application/xml",
        ]
        with patch.object(APIView, "renderer_classes", [JSONRenderer]):
            for accept_header in headers:
                response = self.client.get(
                    "/settings/frontend/",
                    headers={"accept": accept_header},
                )
                payload = self._assert_json_without_template(
                    response,
                    HTTPStatus.NOT_ACCEPTABLE,
                )
                assert "detail" in payload

    def test_q_zero_json_accept_header_still_returns_json_without_template(self):
        """DRF ignores quality weights during matching and still renders JSON."""
        with patch.object(APIView, "renderer_classes", [JSONRenderer]):
            response = self.client.get(
                "/settings/frontend/",
                headers={"accept": "text/html;q=1.0, application/json;q=0"},
            )

        payload = self._assert_json_without_template(response, HTTPStatus.OK)
        assert "allow_add_user" in payload

    def test_api_format_query_returns_json_404(self):
        """Reject ?format=api with a JSON 404 when BrowsableAPIRenderer is disabled."""
        with patch.object(APIView, "renderer_classes", [JSONRenderer]):
            response = self.client.get("/settings/frontend/?format=api")

        payload = self._assert_json_without_template(response, HTTPStatus.NOT_FOUND)
        assert "detail" in payload

    def test_docs_and_schema_endpoints_keep_working(self):
        """Keep Swagger UI and OpenAPI schema negotiation working."""
        with patch.object(APIView, "renderer_classes", [JSONRenderer]):
            docs = self.client.get("/docs/", headers={"accept": BROWSER_ACCEPT_HEADER})
            schema_yaml = self.client.get("/schema/")
            schema_json = self.client.get("/schema/?format=json")

        assert docs.status_code == HTTPStatus.OK
        assert docs["Content-Type"].startswith("text/html")

        assert schema_yaml.status_code == HTTPStatus.OK
        assert schema_yaml["Content-Type"].startswith("application/vnd.oai.openapi")

        assert schema_json.status_code == HTTPStatus.OK
        assert schema_json["Content-Type"].startswith(
            "application/vnd.oai.openapi+json",
        )
        assert "openapi" in json.loads(schema_json.content)

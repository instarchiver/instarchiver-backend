"""Tests for build-time static API docs and production serving."""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

STRIPPED_ENV_KEYS = (
    "DJANGO_READ_DOT_ENV_FILE",
    "DJANGO_DEBUG",
    "DJANGO_STATIC_DOCS_DIR",
    "REDIS_URL",
)


def _build_production_env(
    static_docs_dir: Path,
    extra: dict[str, str] | None = None,
) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in STRIPPED_ENV_KEYS}
    env.update(
        {
            "DJANGO_SETTINGS_MODULE": "config.settings.production",
            "DJANGO_DEBUG": "False",
            "DJANGO_SECRET_KEY": "test-secret-key",
            "DJANGO_ADMIN_URL": "admin/",
            "MAILGUN_API_KEY": "test-mailgun-key",
            "MAILGUN_DOMAIN": "example.com",
            "SENTRY_DSN": "",
            "DATABASE_URL": "postgres://user:pass@localhost:5432/db",
            "REDIS_URL": os.environ.get("REDIS_URL", "redis://redis:6379/0"),
            "DJANGO_STATIC_DOCS_DIR": str(static_docs_dir),
        },
    )
    if extra:
        env.update(extra)
    return env


def _run_production_python(
    script: str,
    static_docs_dir: Path,
    extra_env: dict[str, str] | None = None,
) -> None:
    result = subprocess.run(  # noqa: S603
        [sys.executable, "-c", textwrap.dedent(script)],
        env=_build_production_env(static_docs_dir, extra_env),
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


def test_build_and_serve_static_production_docs(tmp_path: Path):
    """Build static docs once and verify WhiteNoise, schema negotiation, and CSRF."""
    docs_root = tmp_path / "static_docs"
    build_script = """
        import json
        from pathlib import Path
        import django
        import yaml

        django.setup()

        from core.utils.api_docs import build_static_api_docs

        docs_dir = build_static_api_docs()
        expected = (
            "index.html",
            "index.html.gz",
            "schema.json",
            "schema.json.gz",
            "schema.yaml",
            "schema.yaml.gz",
        )
        for name in expected:
            path = docs_dir / name
            assert path.is_file(), f"Missing {path}"
            assert path.stat().st_size > 0, f"Empty {path}"

        schema_json = json.loads((docs_dir / "schema.json").read_text(encoding="utf-8"))
        schema_yaml = yaml.safe_load(
            (docs_dir / "schema.yaml").read_text(encoding="utf-8"),
        )
        expected_servers = [
            {"url": "https://api.instarchiver.net", "description": "Production server"},
        ]
        assert schema_json["servers"] == expected_servers
        assert schema_yaml["servers"] == expected_servers
        assert "/schema/" not in schema_json["paths"]
        assert "/schema/" not in schema_yaml["paths"]

        html = (docs_dir / "index.html").read_text(encoding="utf-8")
        assert "<title>Instarchiver API</title>" in html
        assert "SwaggerUIBundle" in html
        assert "/docs/schema.json" in html
        assert "csrfmiddlewaretoken" not in html
    """
    _run_production_python(build_script, docs_root)

    serve_script = """
        import io
        import tempfile
        from pathlib import Path
        from unittest.mock import patch

        from config.wsgi import application
        from django.conf import settings
        from django.core.management import call_command
        from django.test import Client
        from django.test import RequestFactory
        from django.test import override_settings
        from core.utils.api_docs import StaticDocsView
        from core.utils.api_docs import add_static_docs_headers

        assert settings.STATIC_DOCS_DIR == Path(settings.WHITENOISE_ROOT)

        headers = {}
        assert add_static_docs_headers(headers, "/docs/index.html", "/docs/") is None
        assert headers["X-Frame-Options"] == "DENY"
        yaml_headers = {}
        assert (
            add_static_docs_headers(
                yaml_headers,
                "/docs/schema.yaml",
                "/docs/schema.yaml",
            )
            is None
        )
        assert "X-Frame-Options" not in yaml_headers

        def wsgi_call(method, path, query="", extra_headers=None, scheme="https"):
            captured = {}

            def start_response(status, response_headers, exc_info=None):
                captured["status"] = status
                captured["headers"] = {
                    k.lower(): v for k, v in response_headers
                }

            environ = {
                "REQUEST_METHOD": method,
                "SCRIPT_NAME": "",
                "PATH_INFO": path,
                "QUERY_STRING": query,
                "SERVER_NAME": "api.instarchiver.net",
                "SERVER_PORT": "443" if scheme == "https" else "80",
                "SERVER_PROTOCOL": "HTTP/1.1",
                "HTTP_HOST": "api.instarchiver.net",
                "wsgi.version": (1, 0),
                "wsgi.url_scheme": "http",
                "wsgi.input": io.BytesIO(b""),
                "wsgi.errors": io.StringIO(),
                "wsgi.multithread": True,
                "wsgi.multiprocess": False,
                "wsgi.run_once": False,
            }
            if scheme == "https":
                environ["HTTP_X_FORWARDED_PROTO"] = "https"
            if extra_headers:
                environ.update(extra_headers)
            body = b"".join(application(environ, start_response))
            return captured["status"], captured["headers"], body

        with patch(
            "drf_spectacular.generators.SchemaGenerator.get_schema",
            side_effect=AssertionError("SchemaGenerator must not run in production"),
        ):
            # Redirect / -> /docs/ and SECURE_SSL_REDIRECT behavior.
            status, hdrs, _ = wsgi_call("GET", "/", scheme="http")
            assert status.startswith("301 "), status
            assert hdrs["location"] == "https://api.instarchiver.net/"

            status, hdrs, _ = wsgi_call("GET", "/")
            assert status.startswith("302 "), status
            assert hdrs["location"] == "/docs/"

            # Static docs served by WhiteNoise.
            status, hdrs, _ = wsgi_call(
                "GET",
                "/docs/",
                extra_headers={"HTTP_ACCEPT_ENCODING": "gzip"},
            )
            assert status == "200 OK", status
            assert hdrs["content-type"].startswith("text/html")
            assert hdrs["content-encoding"] == "gzip"
            assert hdrs["x-frame-options"] == "DENY"
            assert hdrs["access-control-allow-origin"] == "*"
            assert "max-age=60" in hdrs["cache-control"]
            assert "public" in hdrs["cache-control"]

            status, hdrs, _ = wsgi_call("GET", "/docs")
            assert status in ("301 Moved Permanently", "302 Found"), status
            assert hdrs["location"] in ("docs/", "/docs/"), hdrs["location"]

            status, hdrs, _ = wsgi_call(
                "GET",
                "/docs/schema.json",
                extra_headers={"HTTP_ACCEPT_ENCODING": "gzip"},
            )
            assert status == "200 OK", status
            assert hdrs["content-type"].startswith("application/json")
            assert hdrs["content-encoding"] == "gzip"
            assert hdrs["access-control-allow-origin"] == "*"
            assert "max-age=60" in hdrs["cache-control"]
            assert "public" in hdrs["cache-control"]

            status, hdrs, _ = wsgi_call(
                "GET",
                "/docs/schema.yaml",
                extra_headers={"HTTP_ACCEPT_ENCODING": "gzip"},
            )
            assert status == "200 OK", status
            assert hdrs["content-type"].startswith("application/vnd.oai.openapi")
            assert hdrs["content-encoding"] == "gzip"
            assert hdrs["access-control-allow-origin"] == "*"

            status, _, _ = wsgi_call("POST", "/docs/")
            assert status == "405 Method Not Allowed", status

            # Schema endpoint via Client(enforce_csrf_checks=True) and WSGI.
            with tempfile.TemporaryDirectory() as static_tmp:
                with override_settings(
                    STATIC_ROOT=static_tmp,
                    STORAGES={
                        "default": settings.STORAGES["default"],
                        "staticfiles": {
                            "BACKEND": settings.STORAGES["staticfiles"]["BACKEND"],
                            "OPTIONS": {"location": static_tmp},
                        },
                    },
                ):
                    call_command("collectstatic", "--noinput", verbosity=0)
                    client = Client(enforce_csrf_checks=True)
                    base_kw = {"secure": True, "HTTP_HOST": "api.instarchiver.net"}

                    resp = client.get("/schema", **base_kw)
                    assert resp.status_code == 301
                    assert resp["Location"] == "/schema/"

                    resp = client.get("/schema/", **base_kw)
                    assert resp.status_code == 200
                    assert (
                        resp["Content-Type"]
                        == "application/vnd.oai.openapi; charset=utf-8"
                    )
                    assert "Instarchiver API.yaml" in resp["Content-Disposition"]
                    assert resp["Cache-Control"] == "public, max-age=60"
                    vary_tokens = {v.strip().lower() for v in resp["Vary"].split(",")}
                    assert "accept" in vary_tokens, resp["Vary"]

                    resp = client.get("/schema/?format=json", **base_kw)
                    assert resp.status_code == 200
                    assert resp["Content-Type"] == "application/vnd.oai.openapi+json"
                    assert "Instarchiver API.json" in resp["Content-Disposition"]

                    resp = client.get("/schema/?format=yaml", **base_kw)
                    assert resp.status_code == 200
                    assert (
                        resp["Content-Type"]
                        == "application/vnd.oai.openapi; charset=utf-8"
                    )

                    resp = client.get("/schema/?format=xml", **base_kw)
                    assert resp.status_code == 404

                    accept_cases = [
                        ("application/json", 200, "application/json"),
                        (
                            "application/json; charset=utf-8",
                            200,
                            "application/json",
                        ),
                        (
                            "application/yaml",
                            200,
                            "application/yaml; charset=utf-8",
                        ),
                        (
                            "application/vnd.oai.openapi; version=3.0.3",
                            200,
                            "application/vnd.oai.openapi; charset=utf-8",
                        ),
                        (
                            "application/vnd.oai.openapi+json",
                            200,
                            "application/vnd.oai.openapi+json",
                        ),
                        (
                            "application/json,*/*",
                            200,
                            "application/json",
                        ),
                        ("application/xml", 406, None),
                        ("", 406, None),
                        ("application/json;q=0", 406, None),
                        (
                            "application/vnd.oai.openapi;q=0, */*;q=0.5",
                            200,
                            "application/yaml; charset=utf-8",
                        ),
                    ]
                    for accept, expected_status, expected_ct in accept_cases:
                        resp = client.get("/schema/", HTTP_ACCEPT=accept, **base_kw)
                        assert resp.status_code == expected_status, (
                            f"Accept={accept!r}: got {resp.status_code}"
                        )
                        if expected_ct is not None:
                            assert resp["Content-Type"] == expected_ct, (
                                f"Accept={accept!r}: got {resp['Content-Type']}"
                            )

                    post_resp = client.post("/schema/", **base_kw)
                    assert post_resp.status_code == 405, post_resp.status_code

            head_status, head_hdrs, head_body = wsgi_call("HEAD", "/schema/")
            get_status, get_hdrs, get_body = wsgi_call("GET", "/schema/")
            assert head_status == "200 OK"
            assert get_status == "200 OK"
            assert head_body == b""
            assert int(head_hdrs["content-length"]) == len(get_body)

            post_status, _, _ = wsgi_call("POST", "/schema/")
            assert post_status == "405 Method Not Allowed", post_status

            # Direct StaticDocsView fallback behavior.
            rf = RequestFactory()
            view = StaticDocsView.as_view()
            direct_get = view(rf.get("/docs/"))
            direct_head = view(rf.head("/docs/"))
            direct_post = view(rf.post("/docs/"))
            assert direct_get.status_code == 200
            assert direct_get["Content-Type"] == "text/html; charset=utf-8"
            assert direct_head.status_code == 200
            assert direct_head.content == b""
            assert int(direct_head["Content-Length"]) == len(direct_get.content)
            assert direct_post.status_code == 405

            (settings.STATIC_DOCS_DIR / "docs" / "index.html").unlink()
            missing_resp = view(rf.get("/docs/"))
            assert missing_resp.status_code == 404
    """
    _run_production_python(serve_script, docs_root)


def test_missing_static_docs_dir_disables_whitenoise_root_and_returns_404(
    tmp_path: Path,
):
    """Do not warn or crash when STATIC_DOCS_DIR has not been built."""
    missing_dir = tmp_path / "does_not_exist"
    script = """
        import warnings
        import django

        django.setup()

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            from config.wsgi import application  # noqa: F401
            from django.conf import settings
            from django.test import Client

            assert settings.WHITENOISE_ROOT is None
            client = Client()
            resp = client.get(
                "/schema/",
                secure=True,
                HTTP_HOST="api.instarchiver.net",
            )
            assert resp.status_code == 404
            docs_resp = client.get(
                "/docs/",
                secure=True,
                HTTP_HOST="api.instarchiver.net",
            )
            assert docs_resp.status_code == 404
            assert not [
                w
                for w in caught
                if "WHITENOISE_ROOT" in str(w.message)
                or str(settings.STATIC_DOCS_DIR) in str(w.message)
            ], [str(w.message) for w in caught]
    """
    _run_production_python(script, missing_dir)


def test_api_docs_header_helper_avoids_eager_heavy_imports(tmp_path: Path):
    """Importing add_static_docs_headers must not import drf_spectacular."""
    result = subprocess.run(  # noqa: S603
        [
            sys.executable,
            "-c",
            textwrap.dedent(
                """
                import sys
                from core.utils.api_docs import add_static_docs_headers
                assert callable(add_static_docs_headers)
                assert "drf_spectacular" not in sys.modules
                assert "whitenoise" not in sys.modules
                """,
            ),
        ],
        env=_build_production_env(tmp_path / "empty"),
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr

"""Tests for production WSGI, Gunicorn gthread, and database connection settings."""

import os
import re
import subprocess
import sys
import textwrap
from pathlib import Path

from django.test import TestCase

BASE_DIR = Path(__file__).resolve().parent.parent

STRIPPED_ENV_KEYS = (
    "CONN_MAX_AGE",
    "DB_CONN_TIMEOUT",
    "DJANGO_READ_DOT_ENV_FILE",
    "DJANGO_DEBUG",
    "REDIS_URL",
)


def _build_production_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """Return a clean environment for loading production settings."""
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
        },
    )
    if extra:
        env.update(extra)
    return env


def _run_production_python(script: str, extra_env: dict[str, str] | None = None):
    """Run a Python snippet under config.settings.production in a subprocess."""
    result = subprocess.run(  # noqa: S603
        [sys.executable, "-c", textwrap.dedent(script)],
        env=_build_production_env(extra_env),
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


class ProductionWSGISettingsTest(TestCase):
    """Verify production WSGI and persistent database connection settings."""

    def test_production_database_settings_and_driver_params(self):
        """Enable persistent connections and disable psycopg3 prepared statements."""
        script = """
            import django
            django.setup()
            from django.conf import settings
            from django.db import connections

            db = settings.DATABASES["default"]
            assert db["CONN_MAX_AGE"] == 60
            assert db["CONN_HEALTH_CHECKS"] is True
            assert db["DISABLE_SERVER_SIDE_CURSORS"] is True
            assert db["OPTIONS"]["connect_timeout"] == 10
            assert db["OPTIONS"]["prepare_threshold"] is None

            params = connections["default"].get_connection_params()
            assert params["prepare_threshold"] is None
            assert params["connect_timeout"] == 10
        """
        _run_production_python(script)

    def test_production_conn_max_age_env_override(self):
        """Allow disabling persistent connections via CONN_MAX_AGE=0."""
        script = """
            import django
            django.setup()
            from django.conf import settings

            assert settings.DATABASES["default"]["CONN_MAX_AGE"] == 0
        """
        _run_production_python(script, extra_env={"CONN_MAX_AGE": "0"})

    def test_production_wsgi_handles_consecutive_and_concurrent_health_checks(self):
        """Serve async HealthCheckView cleanly across sequential and threaded calls."""
        script = """
            import io
            import json
            from concurrent.futures import ThreadPoolExecutor

            from config.wsgi import application

            def call_health():
                captured = {}

                def start_response(status, headers, exc_info=None):
                    captured["status"] = status
                    captured["headers"] = headers

                environ = {
                    "REQUEST_METHOD": "GET",
                    "SCRIPT_NAME": "",
                    "PATH_INFO": "/health/",
                    "QUERY_STRING": "format=json",
                    "SERVER_NAME": "api.instarchiver.net",
                    "SERVER_PORT": "443",
                    "SERVER_PROTOCOL": "HTTP/1.1",
                    "HTTP_HOST": "api.instarchiver.net",
                    "HTTP_X_FORWARDED_PROTO": "https",
                    "wsgi.version": (1, 0),
                    "wsgi.url_scheme": "https",
                    "wsgi.input": io.BytesIO(b""),
                    "wsgi.errors": io.StringIO(),
                    "wsgi.multithread": True,
                    "wsgi.multiprocess": False,
                    "wsgi.run_once": False,
                }
                chunks = list(application(environ, start_response))
                body = b"".join(chunks)
                assert captured["status"] == "200 OK", (
                    f"{captured['status']}: {body!r}"
                )
                payload = json.loads(body)
                assert isinstance(payload, dict)
                assert payload

            call_health()
            call_health()

            with ThreadPoolExecutor(max_workers=4) as executor:
                futures = [executor.submit(call_health) for _ in range(4)]
                for future in futures:
                    future.result()
        """
        _run_production_python(script)

    def test_production_start_script_uses_wsgi_gthread(self):
        """Run Gunicorn with config.wsgi:application and gthread workers."""
        content = (BASE_DIR / "compose/production/django/start").read_text()
        assert "config.wsgi:application" in content
        assert "-k gthread" in content
        assert "--workers 3" in content
        assert "--threads 4" in content
        assert "--max-requests 5000" in content
        assert "--max-requests-jitter 500" in content
        assert "config.asgi:application" not in content
        assert "uvicorn_worker" not in content

    def test_production_compose_isolates_celery_conn_max_age(self):
        """Keep Celery and Flower services on CONN_MAX_AGE=0."""
        content = (BASE_DIR / "docker-compose.production.yml").read_text()
        for service in ("celeryworker:", "celerybeat:", "flower:"):
            section_start = content.index(f"\n  {service}") + 1
            after_header = section_start + len(f"  {service}")
            next_match = re.search(r"\n  [a-z]", content[after_header:])
            block = (
                content[section_start:]
                if next_match is None
                else content[section_start : after_header + next_match.start()]
            )
            assert "CONN_MAX_AGE=0" in block, f"{service} must set CONN_MAX_AGE=0"

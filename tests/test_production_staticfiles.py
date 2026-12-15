"""Tests for production staticfiles and WhiteNoise configuration."""

import os
import subprocess
import sys
import textwrap

from django.test import TestCase

STRIPPED_ENV_KEYS = (
    "AWS_STORAGE_BUCKET_NAME",
    "AWS_S3_ENDPOINT_URL",
    "AWS_S3_ACCESS_KEY_ID",
    "AWS_S3_SECRET_ACCESS_KEY",
    "AWS_S3_CUSTOM_DOMAIN",
    "AWS_S3_MAX_MEMORY_SIZE",
    "DJANGO_READ_DOT_ENV_FILE",
    "DJANGO_DEBUG",
)


def _build_production_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """Return a clean environment matching the production Dockerfile build args."""
    env = {k: v for k, v in os.environ.items() if k not in STRIPPED_ENV_KEYS}
    env.update(
        {
            "DJANGO_SETTINGS_MODULE": "config.settings.production",
            "DJANGO_DEBUG": "False",
            "DJANGO_SECRET_KEY": "build-time-dummy",
            "DJANGO_ADMIN_URL": "admin/",
            "MAILGUN_API_KEY": "build-time-dummy",
            "MAILGUN_DOMAIN": "example.com",
            "SENTRY_DSN": "",
            "DATABASE_URL": "postgres://build:build@localhost:5432/build",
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


class ProductionStaticfilesSettingsTest(TestCase):
    """Verify production staticfiles use WhiteNoise and build-time collectstatic."""

    def test_staticfiles_uses_whitenoise_when_s3_configured(self):
        """Use WhiteNoise for staticfiles while keeping S3Boto3Storage for media."""
        script = """
            import django
            django.setup()
            from django.conf import settings
            assert settings.AWS_S3_CONFIGURED is True
            assert (
                settings.STORAGES["default"]["BACKEND"]
                == "storages.backends.s3boto3.S3Boto3Storage"
            )
            assert (
                settings.STORAGES["staticfiles"]["BACKEND"]
                == "whitenoise.storage.CompressedManifestStaticFilesStorage"
            )
            assert "whitenoise.middleware.WhiteNoiseMiddleware" in settings.MIDDLEWARE
            sec_idx = settings.MIDDLEWARE.index(
                "django.middleware.security.SecurityMiddleware",
            )
            wn_idx = settings.MIDDLEWARE.index(
                "whitenoise.middleware.WhiteNoiseMiddleware",
            )
            cors_idx = settings.MIDDLEWARE.index(
                "corsheaders.middleware.CorsMiddleware",
            )
            assert wn_idx == sec_idx + 1
            assert wn_idx < cors_idx
        """
        _run_production_python(
            script,
            extra_env={
                "AWS_STORAGE_BUCKET_NAME": "bucket",
                "AWS_S3_ENDPOINT_URL": "https://r2.example.com",
                "AWS_S3_ACCESS_KEY_ID": "key",
                "AWS_S3_SECRET_ACCESS_KEY": "secret",
                "AWS_S3_CUSTOM_DOMAIN": "cdn.instarchiver.net",
            },
        )

    def test_staticfiles_uses_whitenoise_without_s3(self):
        """Use FileSystemStorage for media and WhiteNoise for staticfiles without S3."""
        script = """
            import django
            django.setup()
            from django.conf import settings
            assert settings.AWS_S3_CONFIGURED is False
            assert (
                settings.STORAGES["default"]["BACKEND"]
                == "django.core.files.storage.FileSystemStorage"
            )
            assert (
                settings.STORAGES["staticfiles"]["BACKEND"]
                == "whitenoise.storage.CompressedManifestStaticFilesStorage"
            )
            assert "whitenoise.middleware.WhiteNoiseMiddleware" in settings.MIDDLEWARE
        """
        _run_production_python(script)

    def test_collectstatic_and_whitenoise_serve_hashed_gzip_response(self):
        """Collect staticfiles and verify WhiteNoise serves gzipped immutable assets."""
        script = """
            import json
            import tempfile
            from pathlib import Path

            import django

            django.setup()

            from django.conf import settings
            from django.contrib.staticfiles.storage import staticfiles_storage
            from django.core.management import call_command
            from django.test import Client
            from django.test import override_settings

            with tempfile.TemporaryDirectory() as tmpdir:
                with override_settings(
                    STATIC_ROOT=tmpdir,
                    STORAGES={
                        "default": settings.STORAGES["default"],
                        "staticfiles": {
                            "BACKEND": settings.STORAGES["staticfiles"]["BACKEND"],
                            "OPTIONS": {"location": tmpdir},
                        },
                    },
                ):
                    call_command("collectstatic", "--noinput", "--clear", verbosity=0)
                    manifest_path = Path(tmpdir) / "staticfiles.json"
                    assert manifest_path.exists()
                    manifest = json.loads(manifest_path.read_text())
                    hashed = manifest["paths"]["css/project.css"]
                    assert (Path(tmpdir) / hashed).exists()
                    assert (Path(tmpdir) / f"{hashed}.gz").exists()
                    expected_url = f"/static/{hashed}"
                    assert staticfiles_storage.url("css/project.css") == expected_url

                    client = Client()
                    response = client.get(
                        expected_url,
                        secure=True,
                        HTTP_HOST="api.instarchiver.net",
                        HTTP_ACCEPT_ENCODING="gzip",
                    )
                    assert response.status_code == 200
                    assert response["Content-Encoding"] == "gzip"
                    assert "immutable" in response["Cache-Control"]
                    assert response["Vary"] == "Accept-Encoding"
        """
        _run_production_python(script)

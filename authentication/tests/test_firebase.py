"""Tests for thread-safe Firebase app initialization."""

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.core.exceptions import ImproperlyConfigured

from authentication import firebase


def _service_account_json(project_id: str) -> str:
    return json.dumps(
        {
            "type": "service_account",
            "project_id": project_id,
            "private_key_id": "key-id",
            "private_key": "fake-key",
            "client_email": f"bot@{project_id}.iam.gserviceaccount.com",
        },
    )


def test_get_firebase_app_is_thread_safe_and_initializes_once():
    """Concurrent calls with the same credentials share one initialized app."""
    raw_json = _service_account_json("proj-one")
    apps: dict[str, object] = {}
    init_calls: list[str] = []
    barrier = threading.Barrier(8)

    def fake_get_app(name="[DEFAULT]"):
        if name not in apps:
            raise ValueError(name)
        return apps[name]

    def fake_initialize_app(cred, name="[DEFAULT]"):
        time.sleep(0.02)
        if name in apps:
            msg = f"App {name} already exists"
            raise ValueError(msg)
        app = object()
        apps[name] = app
        init_calls.append(name)
        return app

    setting = SimpleNamespace(service_account_json=raw_json)
    with (
        patch("settings.models.FirebaseAdminSetting.get_solo", return_value=setting),
        patch.object(firebase.credentials, "Certificate", return_value=object()),
        patch.object(firebase.firebase_admin, "get_app", side_effect=fake_get_app),
        patch.object(
            firebase.firebase_admin,
            "initialize_app",
            side_effect=fake_initialize_app,
        ),
        patch.object(firebase.firebase_admin, "delete_app") as mock_delete,
    ):

        def worker():
            barrier.wait()
            return firebase._get_firebase_app()  # noqa: SLF001

        with ThreadPoolExecutor(max_workers=8) as executor:
            results = list(executor.map(lambda _: worker(), range(8)))

    assert len(init_calls) == 1
    assert len({id(app) for app in results}) == 1
    mock_delete.assert_not_called()


def test_get_firebase_app_rotates_credentials_without_deleting_old_app():
    """Changing credentials initializes a new named app without calling delete_app."""
    apps: dict[str, object] = {}
    first = SimpleNamespace(service_account_json=_service_account_json("proj-one"))
    second = SimpleNamespace(service_account_json=_service_account_json("proj-two"))

    def fake_get_app(name="[DEFAULT]"):
        if name not in apps:
            raise ValueError(name)
        return apps[name]

    def fake_initialize_app(cred, name="[DEFAULT]"):
        app = SimpleNamespace(name=name)
        apps[name] = app
        return app

    with (
        patch(
            "settings.models.FirebaseAdminSetting.get_solo",
            side_effect=[first, second],
        ),
        patch.object(firebase.credentials, "Certificate", return_value=object()),
        patch.object(firebase.firebase_admin, "get_app", side_effect=fake_get_app),
        patch.object(
            firebase.firebase_admin,
            "initialize_app",
            side_effect=fake_initialize_app,
        ),
        patch.object(firebase.firebase_admin, "delete_app") as mock_delete,
    ):
        app_one = firebase._get_firebase_app()  # noqa: SLF001
        app_two = firebase._get_firebase_app()  # noqa: SLF001

    assert app_one is not app_two
    assert app_one.name != app_two.name
    mock_delete.assert_not_called()


@pytest.mark.parametrize("raw_json", ["", "not-json"])
def test_get_firebase_app_raises_on_missing_or_invalid_json(raw_json):
    """Raise ImproperlyConfigured when stored credentials are missing or invalid."""
    setting = SimpleNamespace(service_account_json=raw_json)
    with (
        patch("settings.models.FirebaseAdminSetting.get_solo", return_value=setting),
        pytest.raises(ImproperlyConfigured),
    ):
        firebase._get_firebase_app()  # noqa: SLF001

import hashlib
import json
import threading
from typing import Any

import firebase_admin
from django.core.exceptions import ImproperlyConfigured
from firebase_admin import auth
from firebase_admin import credentials

_firebase_app_lock = threading.Lock()


def _load_firebase_credentials():
    """Load Firebase credentials and a deterministic app name from database settings."""
    try:
        from settings.models import FirebaseAdminSetting  # noqa: PLC0415
    except ImportError as e:
        msg = "FirebaseAdminSetting model not found"
        raise ImproperlyConfigured(msg) from e

    try:
        firebase_settings = FirebaseAdminSetting.get_solo()
    except Exception as e:
        msg = "Cannot access Firebase settings"
        raise ImproperlyConfigured(msg) from e

    raw_json = firebase_settings.service_account_json
    if raw_json:
        try:
            service_account_data = json.loads(raw_json)
            cred = credentials.Certificate(service_account_data)
        except (json.JSONDecodeError, ValueError) as e:
            msg = "Invalid Firebase service account JSON content"
            raise ImproperlyConfigured(msg) from e
        digest = hashlib.sha256(raw_json.encode()).hexdigest()[:16]
        return cred, f"firebase-{digest}"

    msg = "Firebase service account JSON content not configured"
    raise ImproperlyConfigured(msg)


def _get_firebase_app():
    """Return a Firebase app matching the current database credentials."""
    cred, app_name = _load_firebase_credentials()
    with _firebase_app_lock:
        try:
            return firebase_admin.get_app(app_name)
        except ValueError:
            return firebase_admin.initialize_app(cred, name=app_name)


def validate_token(token: str) -> dict[str, Any]:
    """
    Validate and decode a Firebase authentication token.

    This function verifies the validity of a Firebase ID token and returns
    the decoded payload.

    Args:
        token (str): The Firebase ID token to validate.

    Returns:
        dict: The decoded token payload containing user information like
        UID, email, etc.

    Raises:
        Exception: If the token is invalid or verification fails.
    """
    app = _get_firebase_app()
    try:
        return auth.verify_id_token(token, app=app)
    except Exception as e:
        msg = "Invalid token"
        raise Exception(msg) from e  # noqa: TRY002


def get_user_info(token: str) -> dict[str, Any]:
    """
    Retrieves user information from a Firebase authentication token.

    This function verifies the provided token, extracts the user ID (uid),
    fetches the user information from Firebase, and formats the user's details.

    Args:
        token (str): The Firebase authentication token to verify.

    Returns:
        dict: A dictionary containing the user's information with the following keys:
            - uid (str): The user's unique identifier.
            - email (str): The user's email address.
            - name (str): The user's full name from display_name.
            - photo_url (str): The URL to the user's profile photo.

    Raises:
        Exception: If the token is invalid or there's an issue with
        Firebase authentication.
    """
    app = _get_firebase_app()
    decoded_token = auth.verify_id_token(token, app=app)
    uid = decoded_token["uid"]
    user = auth.get_user(uid, app=app)

    return {
        "uid": user.uid,
        "email": user.email,
        "name": user.display_name or "",
        "photo_url": user.photo_url,
    }

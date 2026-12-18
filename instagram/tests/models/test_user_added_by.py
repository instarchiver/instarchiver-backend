from unittest.mock import patch

import pytest
from django.contrib.auth.models import AnonymousUser
from django.db import IntegrityError

from core.users.tests.factories import UserFactory
from instagram.models import User
from instagram.tests.factories import InstagramUserFactory

pytestmark = pytest.mark.django_db


def _raw(**owner_extra):
    owner = {"id": "123", "username": "target", "fullName": "Target", **owner_extra}
    return {"owner": owner}


@pytest.fixture(autouse=True)
def _no_side_effects():
    with (
        patch("instagram.signals.user.update_profile_picture_from_url.delay"),
        patch("instagram.tasks.user.auto_update_user_profile.delay"),
    ):
        yield


def test_owner_set_on_create():
    adder = UserFactory()
    user, created = User.get_or_create_from_raw(_raw(), added_by=adder)
    assert created is True
    assert user.added_by_id == adder.id
    assert user.history.first().added_by_id == adder.id


def test_second_user_does_not_overwrite_owner():
    first, second = UserFactory(), UserFactory()
    User.get_or_create_from_raw(_raw(), added_by=first)
    user, created = User.get_or_create_from_raw(_raw(), added_by=second)
    assert created is False
    user.refresh_from_db()
    assert user.added_by_id == first.id


def test_race_keeps_existing_owner():
    first, second = UserFactory(), UserFactory()
    existing = InstagramUserFactory(
        instagram_id="123",
        username="target",
        added_by=first,
    )
    with (
        patch.object(
            User.objects,
            "filter",
            side_effect=[User.objects.none(), User.objects.filter(pk=existing.pk)],
        ),
        patch.object(User, "save", side_effect=IntegrityError("duplicate key")),
    ):
        user, created = User.get_or_create_from_raw(_raw(), added_by=second)
    assert created is False
    assert user.added_by_id == first.id


def test_null_added_by():
    user, created = User.get_or_create_from_raw(_raw())
    assert created is True
    assert user.added_by_id is None


def test_existing_row_syncs_is_private_when_payload_has_it():
    existing = InstagramUserFactory(
        instagram_id="123",
        username="target",
        is_private=False,
    )
    user, _ = User.get_or_create_from_raw(_raw(isPrivate=True))
    existing.refresh_from_db()
    assert user.is_private is True
    assert existing.is_private is True
    assert existing.added_by_id is None


def test_existing_row_keeps_is_private_when_payload_lacks_it():
    existing = InstagramUserFactory(
        instagram_id="123",
        username="target",
        is_private=True,
    )
    User.get_or_create_from_raw(_raw())
    User.get_or_create_from_raw(_raw(isPrivate=None))
    existing.refresh_from_db()
    assert existing.is_private is True


def test_can_view_private_content():
    owner, other, staff = UserFactory(), UserFactory(), UserFactory(is_staff=True)
    private = InstagramUserFactory(is_private=True, added_by=owner)
    orphan = InstagramUserFactory(is_private=True, added_by=None)
    public = InstagramUserFactory(is_private=False, added_by=None)

    assert private.can_view_private_content(owner) is True
    assert private.can_view_private_content(staff) is True
    assert private.can_view_private_content(other) is False
    assert private.can_view_private_content(AnonymousUser()) is False
    assert private.can_view_private_content(None) is False
    assert orphan.can_view_private_content(owner) is False
    assert orphan.can_view_private_content(staff) is True
    assert public.can_view_private_content(AnonymousUser()) is True


def test_deleting_adder_nulls_owner():
    adder = UserFactory()
    user, _ = User.get_or_create_from_raw(_raw(), added_by=adder)
    adder.delete()
    user.refresh_from_db()
    assert user.added_by_id is None

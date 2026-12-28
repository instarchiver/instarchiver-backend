from unittest.mock import patch

import pytest
from django.contrib.auth.models import AnonymousUser
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APIClient

from core.users.tests.factories import UserFactory
from instagram.models import User
from instagram.models.user import annotate_owner
from instagram.tests.factories import InstagramUserFactory

pytestmark = pytest.mark.django_db


def _raw(**owner_extra):
    owner = {"id": "123", "username": "target", "fullName": "Target", **owner_extra}
    return {"owner": owner}


def _create_as(creator, **fields):
    user = InstagramUserFactory.build(**fields)
    user._history_user = creator  # noqa: SLF001
    user.save()
    return user


def _owner_id(user):
    return annotate_owner(User.objects.filter(pk=user.pk)).get().owner_id


@pytest.fixture(autouse=True)
def _no_side_effects():
    with (
        patch("instagram.signals.user.update_profile_picture_from_url.delay"),
        patch("instagram.tasks.user.auto_update_user_profile.delay"),
    ):
        yield


def test_owner_is_history_user_of_first_record():
    adder = UserFactory()
    user = _create_as(adder)
    assert _owner_id(user) == adder.id


def test_later_edits_by_other_users_do_not_change_owner():
    adder, editor = UserFactory(), UserFactory()
    user = _create_as(adder)
    user.biography = "edited"
    user._history_user = editor  # noqa: SLF001
    user.save()
    assert user.history.count() == 2  # noqa: PLR2004
    assert _owner_id(user) == adder.id


def test_no_history_user_means_no_owner():
    user = _create_as(None)
    assert _owner_id(user) is None


def test_archive_sets_owner_and_reason():
    adder = UserFactory()
    user, created = User.get_or_create_from_raw(_raw(), archived_by=adder)
    assert created is True
    first = user.history.get(history_type="+")
    assert first.history_user_id == adder.id
    assert first.history_change_reason == "archive"
    assert _owner_id(user) == adder.id


def test_archive_by_none_has_no_owner():
    user, _ = User.get_or_create_from_raw(_raw())
    assert _owner_id(user) is None


def test_second_archiver_does_not_take_ownership():
    first, second = UserFactory(), UserFactory()
    User.get_or_create_from_raw(_raw(), archived_by=first)
    user, created = User.get_or_create_from_raw(_raw(), archived_by=second)
    assert created is False
    assert _owner_id(user) == first.id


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
    private = _create_as(owner, is_private=True)
    orphan = _create_as(None, is_private=True)
    public = _create_as(None, is_private=False)

    assert private.can_view_private_content(owner) is True
    assert private.can_view_private_content(staff) is True
    assert private.can_view_private_content(other) is False
    assert private.can_view_private_content(AnonymousUser()) is False
    assert private.can_view_private_content(None) is False
    assert orphan.can_view_private_content(owner) is False
    assert orphan.can_view_private_content(staff) is True
    assert public.can_view_private_content(AnonymousUser()) is True


def test_can_view_private_content_uses_annotation_without_extra_query(
    django_assert_num_queries,
):
    owner = UserFactory()
    user = _create_as(owner, is_private=True)
    annotated = annotate_owner(User.objects.filter(pk=user.pk)).get()
    with django_assert_num_queries(0):
        assert annotated.can_view_private_content(owner) is True


@patch(
    "instagram.serializers.users.InstagramUser.update_profile_from_api",
    new=lambda self: None,
)
def test_archived_accounts_do_not_count_toward_add_user_quota():
    adder = UserFactory()
    for i in range(5):
        User.get_or_create_from_raw(
            _raw(id=str(1000 + i), username=f"archived{i}"),
            archived_by=adder,
        )
    client = APIClient()
    client.force_authenticate(user=adder)
    response = client.post(
        reverse("instagram:user_list"),
        {"username": "manual_add"},
        format="json",
    )
    assert response.status_code == status.HTTP_201_CREATED
    created = User.objects.get(username="manual_add")
    assert _owner_id(created) == adder.id

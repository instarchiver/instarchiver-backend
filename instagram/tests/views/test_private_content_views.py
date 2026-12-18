from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APIClient

from instagram.tests.factories import InstagramUserFactory
from instagram.tests.factories import PostFactory
from instagram.tests.factories import PostMediaFactory
from instagram.tests.factories import StoryFactory

DjangoUser = get_user_model()
URL_FIELDS = ("thumbnail_url", "media_url")


def _items(response):
    data = response.data
    return data.get("results", [data])


class PrivateContentBase(TestCase):
    def setUp(self):
        cache.clear()
        self.owner = DjangoUser.objects.create_user("owner", password="x")  # noqa: S106
        self.other = DjangoUser.objects.create_user("other", password="x")  # noqa: S106
        self.staff = DjangoUser.objects.create_user(
            "staff",
            password="x",  # noqa: S106
            is_staff=True,
        )
        self.private = self.make_account(is_private=True, owner=self.owner)
        self.public = self.make_account(is_private=False, owner=self.owner)
        self.orphan = self.make_account(is_private=True, owner=None)
        self.client = APIClient()

    def make_account(self, owner, **kwargs):
        """Create an account whose first history row belongs to owner."""
        account = InstagramUserFactory(**kwargs)
        account.history.filter(history_type="+").update(history_user=owner)
        return account

    def get(self, url, user=None, **params):
        client = APIClient()
        if user:
            client.force_authenticate(user)
        return client.get(url, params)

    def story(self, ig_user):
        return StoryFactory(
            user=ig_user,
            media="stories/a.mp4",
            thumbnail="stories/a.jpg",
            media_url="",
            thumbnail_url="",
        )

    def post(self, ig_user):
        post = PostFactory(user=ig_user)
        PostMediaFactory(post=post, reference="1")
        return post

    def assert_locked(self, item):
        assert item["is_locked"] is True
        assert item["blur_data_url"]
        for field in ("thumbnail", "media", "thumbnail_url", "media_url"):
            if field in item and not isinstance(item[field], list):
                assert item[field] is None, field

    def assert_open(self, item):
        assert item["is_locked"] is False


class StoryGatingTest(PrivateContentBase):
    def test_list_owner_other_anon(self):
        self.story(self.private)
        url = reverse("instagram:story_list")
        self.assert_open(_items(self.get(url, self.owner))[0])
        assert _items(self.get(url, self.owner))[0]["media"]
        self.assert_locked(_items(self.get(url, self.other))[0])
        self.assert_locked(_items(self.get(url))[0])
        self.assert_open(_items(self.get(url, self.staff))[0])

    def test_public_unaffected(self):
        self.story(self.public)
        item = _items(self.get(reverse("instagram:story_list")))[0]
        self.assert_open(item)

    def test_null_owner_locked_except_staff(self):
        story = self.story(self.orphan)
        url = reverse("instagram:story_detail", args=[story.story_id])
        self.assert_locked(self.get(url, self.owner).data)
        self.assert_open(self.get(url, self.staff).data)

    def test_detail(self):
        story = self.story(self.private)
        url = reverse("instagram:story_detail", args=[story.story_id])
        assert self.get(url, self.owner).data["media"]
        self.assert_locked(self.get(url).data)

    def test_list_cache_does_not_leak_either_way(self):
        self.story(self.private)
        url = reverse("instagram:story_list")
        assert _items(self.get(url, self.owner))[0]["media"]
        self.assert_locked(_items(self.get(url))[0])
        cache.clear()
        self.assert_locked(_items(self.get(url))[0])
        assert _items(self.get(url, self.owner))[0]["media"]
        self.assert_locked(_items(self.get(url, self.other))[0])

    def test_similar_gated(self):
        a = StoryFactory(user=self.public, embedding=[0.1] * 1536)
        StoryFactory(user=self.private, embedding=[0.2] * 1536)
        url = reverse("instagram:story_similar", args=[a.story_id])
        self.assert_locked(_items(self.get(url))[0])
        self.assert_open(_items(self.get(url, self.owner))[0])


class PostGatingTest(PrivateContentBase):
    def test_list_gating_with_nested_media(self):
        self.post(self.private)
        url = reverse("instagram:post_list")
        owner_item = _items(self.get(url, self.owner))[0]
        self.assert_open(owner_item)
        assert owner_item["media"][0]["media_url"]
        for viewer in (self.other, None):
            item = _items(self.get(url, viewer))[0]
            self.assert_locked(item)
            assert item["media"]
            assert item["media"][0]["media_url"] is None
            assert item["media"][0]["thumbnail_url"] is None
            assert item["media"][0]["media"] is None
            assert "width" in item

    def test_public_unaffected(self):
        self.post(self.public)
        item = _items(self.get(reverse("instagram:post_list")))[0]
        self.assert_open(item)
        assert item["media"][0]["media_url"]

    def test_null_owner_blurs(self):
        post = self.post(self.orphan)
        url = reverse("instagram:post_detail", args=[post.id])
        self.assert_locked(self.get(url, self.owner).data)
        self.assert_open(self.get(url, self.staff).data)

    def test_detail_cache_both_directions(self):
        post = self.post(self.private)
        url = reverse("instagram:post_detail", args=[post.id])
        assert self.get(url, self.owner).data["media"][0]["media_url"]
        self.assert_locked(self.get(url).data)
        cache.clear()
        self.assert_locked(self.get(url).data)
        assert self.get(url, self.owner).data["media"][0]["media_url"]

    @patch("instagram.views.posts.should_count_view", return_value=True)
    @patch("instagram.views.posts.increment_post_view_count")
    def test_detail_still_counts_views(self, mock_task, mock_count):
        assert mock_count
        post = self.post(self.private)
        url = reverse("instagram:post_detail", args=[post.id])
        self.get(url)
        self.get(url)
        assert mock_task.delay.call_count == 2  # noqa: PLR2004

    def test_similar_gated(self):
        a = PostFactory(user=self.public, embedding=[0.1] * 1536)
        PostFactory(user=self.private, embedding=[0.2] * 1536)
        url = reverse("instagram:post_similar", args=[a.id])
        self.assert_locked(_items(self.get(url))[0])
        self.assert_open(_items(self.get(url, self.owner))[0])

    @patch("instagram.views.posts.generate_text_embedding")
    def test_ai_search_gated(self, mock_embed):
        mock_embed.return_value = ([0.1] * 1536, 1)
        PostFactory(user=self.private, embedding=[0.2] * 1536)
        url = reverse("instagram:post_ai_search")
        self.assert_locked(_items(self.get(url, text="x"))[0])
        self.assert_open(_items(self.get(url, self.owner, text="x"))[0])

    def test_query_count_not_per_row(self):
        url = reverse("instagram:post_list")
        for _ in range(2):
            self.post(self.private)
        with CaptureQueriesContext(connection) as few:
            self.get(url)
        cache.clear()
        for _ in range(6):
            self.post(self.private)
        with CaptureQueriesContext(connection) as many:
            self.get(url)
        assert len(many) == len(few)
        assert self.get(url).status_code == status.HTTP_200_OK

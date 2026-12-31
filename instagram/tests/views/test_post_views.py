from base64 import b64decode
from base64 import urlsafe_b64encode
from datetime import timedelta
from unittest.mock import patch
from urllib import parse

from django.core.cache import cache
from django.db import connection
from django.db import transaction
from django.db.models.functions import Cast
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from pgvector.django import HalfVectorField
from pgvector.django import HnswIndex
from pgvector.django import L2Distance
from rest_framework import status
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.test import APIClient
from rest_framework.test import APIRequestFactory

from instagram.models import Post
from instagram.paginations import PostCursorPagination
from instagram.serializers.posts import PostListSerializer
from instagram.tests.factories import InstagramUserFactory
from instagram.tests.factories import PostFactory
from instagram.tests.factories import PostMediaFactory
from instagram.views.mixins import CachedListMixin
from instagram.views.mixins import build_cache_key


class PostListViewTest(TestCase):
    """Test suite for PostListView endpoint."""

    def setUp(self):
        """Set up test client and common test data."""
        cache.clear()
        self.client = APIClient()
        self.url = reverse("instagram:post_list")

    def test_list_posts_success(self):
        """Test successful retrieval of posts list."""
        expected_count = 5
        PostFactory.create_batch(expected_count)

        response = self.client.get(self.url)

        assert response.status_code == status.HTTP_200_OK
        assert "results" in response.data
        assert len(response.data["results"]) == expected_count

    def test_list_posts_unauthenticated_allowed(self):
        """Test unauthenticated access (IsAuthenticatedOrReadOnly)."""
        PostFactory.create_batch(3)

        response = self.client.get(self.url)

        assert response.status_code == status.HTTP_200_OK

    def test_list_posts_pagination(self):
        """Test that pagination works correctly with cursor pagination."""
        # Create posts to test pagination
        total_posts = 15
        PostFactory.create_batch(total_posts)

        response = self.client.get(self.url)

        assert response.status_code == status.HTTP_200_OK
        assert "results" in response.data
        assert "next" in response.data
        assert "previous" in response.data
        assert len(response.data["results"]) == total_posts

    def test_list_posts_with_page_size_param(self):
        """Test custom page size parameter."""
        custom_page_size = 5
        PostFactory.create_batch(10)

        response = self.client.get(self.url, {"page_size": custom_page_size})

        assert response.status_code == status.HTTP_200_OK
        assert len(response.data["results"]) == custom_page_size

    def test_list_posts_max_page_size(self):
        """Test that max page size is enforced (100)."""
        max_page_size = 100
        PostFactory.create_batch(50)

        response = self.client.get(self.url, {"page_size": 200})

        assert response.status_code == status.HTTP_200_OK
        assert len(response.data["results"]) <= max_page_size

    def test_list_posts_ordering_default(self):
        """Test default ordering by post_created_at descending."""
        posts = [PostFactory() for _ in range(5)]

        response = self.client.get(self.url)

        assert response.status_code == status.HTTP_200_OK
        results = response.data["results"]

        expected_ids = [
            p.id for p in sorted(posts, key=lambda p: p.post_created_at, reverse=True)
        ]
        assert [post["id"] for post in results] == expected_ids

    def test_response_structure(self):
        """Test that the response contains expected lean fields."""
        PostFactory()

        response = self.client.get(self.url)

        assert response.status_code == status.HTTP_200_OK
        results = response.data["results"]
        assert len(results) > 0

        first_post = results[0]
        expected_fields = {
            "id",
            "variant",
            "thumbnail",
            "blur_data_url",
            "width",
            "height",
            "caption",
            "updated_at",
            "media",
            "user",
        }
        assert set(first_post.keys()) == expected_fields

    def test_nested_user_structure(self):
        """Test that nested user object contains only username."""
        user = InstagramUserFactory(username="testuser")
        PostFactory(user=user)

        response = self.client.get(self.url)

        assert response.status_code == status.HTTP_200_OK
        results = response.data["results"]
        assert len(results) > 0

        first_post = results[0]
        assert set(first_post["user"].keys()) == {"username"}

    def test_list_query_omits_heavy_columns_and_postmedia_prefetch(self):
        """Post list skips raw_api_data, moderation_result, embedding, and prefetch."""
        user = InstagramUserFactory(raw_api_data={"big": "data"})
        post = PostFactory(
            user=user,
            raw_data={"big": "post"},
            moderation_result={"flagged": False},
            embedding=[0.1] * 1536,
        )
        PostMediaFactory(post=post, media="posts/test.mp4")

        with CaptureQueriesContext(connection) as ctx:
            response = self.client.get(self.url)

        assert response.status_code == status.HTTP_200_OK
        assert len(ctx.captured_queries) == 1
        sql = ctx.captured_queries[0]["sql"]
        for col in (
            '"raw_data"',
            '"raw_api_data"',
            '"moderation_result"',
            '"embedding"',
        ):
            assert col not in sql
        assert 'AS "first_media"' in sql
        assert 'FROM "instagram_postmedia"' not in " ".join(
            q["sql"] for q in ctx.captured_queries[1:]
        )

    def test_first_media_empty_null_and_present(self):
        """first_media returns [] for no rows or empty media, and a URL when set."""
        no_media_post = PostFactory()
        empty_media_post = PostFactory()
        PostMediaFactory(post=empty_media_post, media="")
        with_media_post = PostFactory()
        PostMediaFactory(post=with_media_post, media="posts/first.mp4")
        PostMediaFactory(post=with_media_post, media="posts/second.mp4")

        response = self.client.get(self.url)

        assert response.status_code == status.HTTP_200_OK
        by_id = {p["id"]: p for p in response.data["results"]}
        assert by_id[no_media_post.id]["media"] == []
        assert by_id[empty_media_post.id]["media"] == []
        media = by_id[with_media_post.id]["media"]
        assert len(media) == 1
        assert media[0]["media"].endswith("posts/first.mp4")

    def test_post_list_serializer_without_request_context(self):
        """PostListSerializer returns storage URL directly when no request is passed."""
        post = PostFactory()
        PostMediaFactory(post=post, media="posts/first.mp4")
        annotated = Post.list_queryset().get(pk=post.pk)

        data = PostListSerializer(annotated).data

        assert len(data["media"]) == 1
        assert data["media"][0]["media"].endswith("posts/first.mp4")

    def test_cached_list_mixin_skips_caching_non_200_response(self):
        """CachedListMixin does not cache responses whose status is not 200."""

        class _BaseList:
            def list(self, request, *args, **kwargs):
                return Response(
                    {"detail": "unavailable"},
                    status=status.HTTP_503_SERVICE_UNAVAILABLE,
                )

        class _CachedView(CachedListMixin, _BaseList):
            cache_prefix = "test_non_200"

        request = Request(APIRequestFactory().get(self.url))
        cache_key = build_cache_key("test_non_200", request)

        response = _CachedView().list(request)

        assert response.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
        assert cache.get(cache_key) is None

    def test_empty_list(self):
        """Test response when no posts exist."""
        response = self.client.get(self.url)

        assert response.status_code == status.HTTP_200_OK
        assert "results" in response.data
        assert len(response.data["results"]) == 0

    def test_cursor_pagination_next_page(self):
        """Test navigating to the next page using cursor pagination."""
        page_size = 10
        PostFactory.create_batch(15)

        # Get first page
        response = self.client.get(self.url, {"page_size": page_size})
        assert response.status_code == status.HTTP_200_OK
        assert len(response.data["results"]) == page_size
        assert response.data["next"] is not None

        # Extract cursor from next URL
        next_url = response.data["next"]
        cursor_start = next_url.find("cursor=") + 7
        cursor_end = next_url.find("&", cursor_start)
        if cursor_end == -1:
            cursor = next_url[cursor_start:]
        else:
            cursor = next_url[cursor_start:cursor_end]

        # Get second page
        response = self.client.get(
            self.url,
            {"page_size": page_size, "cursor": cursor},
        )
        assert response.status_code == status.HTTP_200_OK
        # Second page should have remaining 5 posts (15 total - 10 from first page)
        assert len(response.data["results"]) == 5  # noqa: PLR2004

    def test_posts_from_multiple_users(self):
        """Test that posts from multiple users are returned correctly."""
        user1 = InstagramUserFactory(username="user1")
        user2 = InstagramUserFactory(username="user2")

        PostFactory.create_batch(3, user=user1)
        PostFactory.create_batch(2, user=user2)

        response = self.client.get(self.url)

        assert response.status_code == status.HTTP_200_OK
        results = response.data["results"]
        assert len(results) == 5  # noqa: PLR2004

        # Verify we have posts from both users
        usernames = {post["user"]["username"] for post in results}
        assert "user1" in usernames
        assert "user2" in usernames

    def test_post_with_same_user_multiple_times(self):
        """Test that the same user appears correctly in multiple posts."""
        user = InstagramUserFactory(username="multiuser")
        PostFactory.create_batch(3, user=user)

        response = self.client.get(self.url)

        assert response.status_code == status.HTTP_200_OK
        results = response.data["results"]
        assert len(results) == 3  # noqa: PLR2004

        # All posts should have the same user
        for post in results:
            assert post["user"]["username"] == "multiuser"

    def test_search_by_username(self):
        """Test searching posts by user's username."""
        user1 = InstagramUserFactory(username="johndoe")
        user2 = InstagramUserFactory(username="janedoe")
        user3 = InstagramUserFactory(username="alice")

        PostFactory.create_batch(2, user=user1)
        PostFactory.create_batch(2, user=user2)
        PostFactory.create_batch(1, user=user3)

        response = self.client.get(self.url, {"search": "doe"})

        assert response.status_code == status.HTTP_200_OK
        results = response.data["results"]
        assert len(results) == 4  # noqa: PLR2004

        # All results should be from users with "doe" in username
        usernames = {post["user"]["username"] for post in results}
        assert usernames == {"johndoe", "janedoe"}

    def test_search_by_full_name(self):
        """Test searching posts by user's full name."""
        user1 = InstagramUserFactory(username="user1", full_name="John Smith")
        user2 = InstagramUserFactory(username="user2", full_name="Jane Smith")
        user3 = InstagramUserFactory(username="user3", full_name="Bob Johnson")

        PostFactory.create_batch(2, user=user1)
        PostFactory.create_batch(2, user=user2)
        PostFactory.create_batch(1, user=user3)

        response = self.client.get(self.url, {"search": "Smith"})

        assert response.status_code == status.HTTP_200_OK
        results = response.data["results"]
        assert len(results) == 4  # noqa: PLR2004

        # All results should be from users with "Smith" in full_name
        usernames = {post["user"]["username"] for post in results}
        assert usernames == {"user1", "user2"}

    def test_search_by_biography(self):
        """Test searching posts by user's biography."""
        user1 = InstagramUserFactory(
            username="user1",
            biography="I love photography and travel",
        )
        user2 = InstagramUserFactory(
            username="user2",
            biography="Photography enthusiast",
        )
        user3 = InstagramUserFactory(username="user3", biography="Food blogger")

        PostFactory.create_batch(2, user=user1)
        PostFactory.create_batch(2, user=user2)
        PostFactory.create_batch(1, user=user3)

        response = self.client.get(self.url, {"search": "photography"})

        assert response.status_code == status.HTTP_200_OK
        results = response.data["results"]
        assert len(results) == 4  # noqa: PLR2004

        # All results should be from users with "photography" in biography
        usernames = {post["user"]["username"] for post in results}
        assert usernames == {"user1", "user2"}

    def test_search_by_caption(self):
        """Test searching posts by caption content."""
        user1 = InstagramUserFactory(username="user1")
        user2 = InstagramUserFactory(username="user2")
        user3 = InstagramUserFactory(username="user3")

        PostFactory.create_batch(
            2,
            user=user1,
            caption="Beautiful sunset at the beach #sunset #nature",
        )
        PostFactory.create_batch(
            2,
            user=user2,
            caption="Amazing sunset view from the mountains",
        )
        PostFactory.create_batch(1, user=user3, caption="City lights at night")

        response = self.client.get(self.url, {"search": "sunset"})

        assert response.status_code == status.HTTP_200_OK
        results = response.data["results"]
        assert len(results) == 4  # noqa: PLR2004

        # All results should have "sunset" in caption
        for post in results:
            assert "sunset" in post["caption"].lower()

    def test_search_case_insensitive(self):
        """Test that search is case-insensitive."""
        user = InstagramUserFactory(username="TestUser", full_name="Test User")
        PostFactory.create_batch(2, user=user)

        # Test with lowercase
        response = self.client.get(self.url, {"search": "testuser"})
        assert response.status_code == status.HTTP_200_OK
        assert len(response.data["results"]) == 2  # noqa: PLR2004

        # Test with uppercase
        response = self.client.get(self.url, {"search": "TESTUSER"})
        assert response.status_code == status.HTTP_200_OK
        assert len(response.data["results"]) == 2  # noqa: PLR2004

    def test_search_no_results(self):
        """Test search with no matching results."""
        user = InstagramUserFactory(username="testuser")
        PostFactory.create_batch(2, user=user)

        response = self.client.get(self.url, {"search": "nonexistent"})

        assert response.status_code == status.HTTP_200_OK
        assert len(response.data["results"]) == 0

    def test_search_partial_match(self):
        """Test that search works with partial matches."""
        user = InstagramUserFactory(username="photography_lover")
        PostFactory.create_batch(2, user=user)

        response = self.client.get(self.url, {"search": "photo"})

        assert response.status_code == status.HTTP_200_OK
        assert len(response.data["results"]) == 2  # noqa: PLR2004

    def test_filter_by_user(self):
        """Test filtering posts by specific user."""
        user1 = InstagramUserFactory(username="user1")
        user2 = InstagramUserFactory(username="user2")

        PostFactory.create_batch(3, user=user1)
        PostFactory.create_batch(2, user=user2)

        response = self.client.get(self.url, {"user": str(user1.uuid)})

        assert response.status_code == status.HTTP_200_OK
        results = response.data["results"]
        assert len(results) == 3  # noqa: PLR2004

        # All results should be from user1
        for post in results:
            assert post["user"]["username"] == "user1"

    def test_filter_by_user_no_posts(self):
        """Test filtering by user who has no posts."""
        user1 = InstagramUserFactory(username="user1")
        user2 = InstagramUserFactory(username="user2")

        PostFactory.create_batch(3, user=user1)

        response = self.client.get(self.url, {"user": str(user2.uuid)})

        assert response.status_code == status.HTTP_200_OK
        assert len(response.data["results"]) == 0

    def test_filter_by_invalid_user_uuid(self):
        """Test filtering with invalid user UUID."""
        PostFactory.create_batch(2)

        response = self.client.get(self.url, {"user": "invalid-uuid"})

        # Should return 400 or empty results depending on DjangoFilterBackend config
        # Typically returns empty results for invalid UUID
        assert response.status_code in [status.HTTP_200_OK, status.HTTP_400_BAD_REQUEST]

    def test_filter_by_variant_normal(self):
        """Test filtering posts by variant (normal)."""
        user = InstagramUserFactory(username="testuser")
        PostFactory.create_batch(3, user=user, variant=Post.POST_VARIANT_NORMAL)
        PostFactory.create_batch(2, user=user, variant=Post.POST_VARIANT_CAROUSEL)

        response = self.client.get(self.url, {"variant": Post.POST_VARIANT_NORMAL})

        assert response.status_code == status.HTTP_200_OK
        results = response.data["results"]
        assert len(results) == 3  # noqa: PLR2004

        # All results should have normal variant
        for post in results:
            assert post["variant"] == Post.POST_VARIANT_NORMAL

    def test_filter_by_variant_carousel(self):
        """Test filtering posts by variant (carousel)."""
        user = InstagramUserFactory(username="testuser")
        PostFactory.create_batch(3, user=user, variant=Post.POST_VARIANT_NORMAL)
        PostFactory.create_batch(2, user=user, variant=Post.POST_VARIANT_CAROUSEL)

        response = self.client.get(self.url, {"variant": Post.POST_VARIANT_CAROUSEL})

        assert response.status_code == status.HTTP_200_OK
        results = response.data["results"]
        assert len(results) == 2  # noqa: PLR2004

        # All results should have carousel variant
        for post in results:
            assert post["variant"] == Post.POST_VARIANT_CAROUSEL

    def test_combined_search_and_filter(self):
        """Test using search and filter together."""
        user1 = InstagramUserFactory(username="johndoe", full_name="John Doe")
        user2 = InstagramUserFactory(username="janedoe", full_name="Jane Doe")
        user3 = InstagramUserFactory(username="bobsmith", full_name="Bob Smith")

        PostFactory.create_batch(2, user=user1)
        PostFactory.create_batch(2, user=user2)
        PostFactory.create_batch(1, user=user3)

        # Search for "doe" and filter by user1
        response = self.client.get(
            self.url,
            {"search": "doe", "user": str(user1.uuid)},
        )

        assert response.status_code == status.HTTP_200_OK
        results = response.data["results"]
        assert len(results) == 2  # noqa: PLR2004

        # All results should be from user1 and match "doe"
        for post in results:
            assert post["user"]["username"] == "johndoe"
            assert "doe" in post["user"]["username"].lower()

    def test_search_with_pagination(self):
        """Test search functionality works with pagination."""
        user = InstagramUserFactory(username="searchuser")
        PostFactory.create_batch(15, user=user)

        response = self.client.get(self.url, {"search": "searchuser", "page_size": 10})

        assert response.status_code == status.HTTP_200_OK
        assert len(response.data["results"]) == 10  # noqa: PLR2004
        assert response.data["next"] is not None

    def test_filter_with_pagination(self):
        """Test filter functionality works with pagination."""
        user = InstagramUserFactory(username="filteruser")
        PostFactory.create_batch(15, user=user)

        response = self.client.get(
            self.url,
            {"user": str(user.uuid), "page_size": 10},
        )

        assert response.status_code == status.HTTP_200_OK
        assert len(response.data["results"]) == 10  # noqa: PLR2004
        assert response.data["next"] is not None

    def test_ordering_by_created_at_asc(self):
        """Test ordering posts by created_at ascending."""
        posts = [PostFactory() for _ in range(5)]

        response = self.client.get(self.url, {"ordering": "created_at"})

        assert response.status_code == status.HTTP_200_OK
        results = response.data["results"]

        expected_ids = [p.id for p in sorted(posts, key=lambda p: p.created_at)]
        assert [post["id"] for post in results] == expected_ids

    def test_ordering_by_updated_at_desc(self):
        """Test ordering posts by updated_at descending."""
        PostFactory.create_batch(5)

        response = self.client.get(self.url, {"ordering": "-updated_at"})

        assert response.status_code == status.HTTP_200_OK
        results = response.data["results"]

        # Most recently updated post should be first
        updated_at_values = [post["updated_at"] for post in results]
        assert updated_at_values == sorted(updated_at_values, reverse=True)


class PostDetailViewTest(TestCase):
    """Test suite for PostDetailView endpoint."""

    def setUp(self):
        """Set up test client and common test data."""
        cache.clear()
        self.client = APIClient()

    def test_retrieve_post_success(self):
        """Test successful retrieval of a single post."""
        user = InstagramUserFactory(username="testuser")
        post = PostFactory(user=user)

        url = reverse("instagram:post_detail", kwargs={"id": post.id})
        response = self.client.get(url)

        assert response.status_code == status.HTTP_200_OK
        assert response.data["id"] == post.id

    def test_retrieve_post_not_found(self):
        """Test retrieving a non-existent post returns 404."""
        url = reverse(
            "instagram:post_detail",
            kwargs={"id": "9999999999999999999"},
        )
        response = self.client.get(url)

        assert response.status_code == status.HTTP_404_NOT_FOUND

    def test_retrieve_post_unauthenticated_allowed(self):
        """Test unauthenticated access (IsAuthenticatedOrReadOnly)."""
        post = PostFactory()

        url = reverse("instagram:post_detail", kwargs={"id": post.id})
        response = self.client.get(url)

        assert response.status_code == status.HTTP_200_OK

    def test_response_structure(self):
        """Test that the response contains expected lean fields."""
        post = PostFactory()

        url = reverse("instagram:post_detail", kwargs={"id": post.id})
        with CaptureQueriesContext(connection) as ctx:
            response = self.client.get(url)

        assert response.status_code == status.HTTP_200_OK

        expected_fields = {
            "id",
            "variant",
            "thumbnail",
            "blur_data_url",
            "caption",
            "post_created_at",
            "created_at",
            "updated_at",
            "media",
            "user",
        }
        assert set(response.data.keys()) == expected_fields

        for query in ctx.captured_queries:
            sql = query["sql"]
            for col in (
                '"raw_data"',
                '"raw_api_data"',
                '"moderation_result"',
                '"embedding"',
            ):
                assert col not in sql

    def test_nested_user_detail_structure(self):
        """Test that nested user object contains compact fields."""
        user = InstagramUserFactory(username="detailuser")
        post = PostFactory(user=user)

        url = reverse("instagram:post_detail", kwargs={"id": post.id})
        response = self.client.get(url)

        assert response.status_code == status.HTTP_200_OK
        user_data = response.data["user"]
        expected_user_fields = {
            "uuid",
            "username",
            "full_name",
            "profile_picture",
            "is_verified",
            "is_private",
        }
        assert set(user_data.keys()) == expected_user_fields

    def test_post_id_field_matches(self):
        """Test that post id in response matches the requested post."""
        post = PostFactory()

        url = reverse("instagram:post_detail", kwargs={"id": post.id})
        response = self.client.get(url)

        assert response.status_code == status.HTTP_200_OK
        assert response.data["id"] == post.id

    def test_user_uuid_field_matches(self):
        """Test that user UUID in response matches the post's user."""
        user = InstagramUserFactory()
        post = PostFactory(user=user)

        url = reverse("instagram:post_detail", kwargs={"id": post.id})
        response = self.client.get(url)

        assert response.status_code == status.HTTP_200_OK
        assert response.data["user"]["uuid"] == str(user.uuid)

    def test_media_list_structure(self):
        """Test that media list contains expected fields."""
        user = InstagramUserFactory(username="mediauser")
        post = PostFactory(user=user)
        PostMediaFactory.create_batch(3, post=post)

        url = reverse("instagram:post_detail", kwargs={"id": post.id})
        response = self.client.get(url)

        assert response.status_code == status.HTTP_200_OK
        media_list = response.data["media"]
        assert len(media_list) == 3  # noqa: PLR2004

        expected_media_fields = {"id", "media", "thumbnail", "blur_data_url"}

        for media in media_list:
            assert set(media.keys()) == expected_media_fields

    def test_media_list_empty(self):
        """Test that media list is empty for posts without media."""
        user = InstagramUserFactory(username="nomediauser")
        post = PostFactory(user=user)

        url = reverse("instagram:post_detail", kwargs={"id": post.id})
        response = self.client.get(url)

        assert response.status_code == status.HTTP_200_OK
        media_list = response.data["media"]
        assert len(media_list) == 0

    def test_post_variant_normal(self):
        """Test retrieving a post with normal variant."""
        user = InstagramUserFactory(username="normaluser")
        post = PostFactory(user=user, variant=Post.POST_VARIANT_NORMAL)

        url = reverse("instagram:post_detail", kwargs={"id": post.id})
        response = self.client.get(url)

        assert response.status_code == status.HTTP_200_OK
        assert response.data["variant"] == Post.POST_VARIANT_NORMAL

    def test_post_variant_carousel(self):
        """Test retrieving a post with carousel variant."""
        user = InstagramUserFactory(username="carouseluser")
        post = PostFactory(user=user, variant=Post.POST_VARIANT_CAROUSEL)

        url = reverse("instagram:post_detail", kwargs={"id": post.id})
        response = self.client.get(url)

        assert response.status_code == status.HTTP_200_OK
        assert response.data["variant"] == Post.POST_VARIANT_CAROUSEL

    def test_post_with_multiple_media(self):
        """Test retrieving a carousel post with multiple media items."""
        user = InstagramUserFactory(username="carouseluser")
        post = PostFactory(user=user, variant=Post.POST_VARIANT_CAROUSEL)
        media_items = PostMediaFactory.create_batch(5, post=post)

        url = reverse("instagram:post_detail", kwargs={"id": post.id})
        response = self.client.get(url)

        assert response.status_code == status.HTTP_200_OK
        assert response.data["variant"] == Post.POST_VARIANT_CAROUSEL
        assert len(response.data["media"]) == 5  # noqa: PLR2004

        # Verify all media items are returned
        returned_media_ids = {media["id"] for media in response.data["media"]}
        expected_media_ids = {media.id for media in media_items}
        assert returned_media_ids == expected_media_ids

    def _cache_key(self, url: str) -> str:
        request = Request(APIRequestFactory().get(url))
        return build_cache_key("post_detail", request)

    def test_cache_hit_on_second_request(self):
        """Test that second request to same post uses cache."""

        # Clear cache before test
        cache.clear()

        user = InstagramUserFactory(username="cacheuser")
        post = PostFactory(user=user)

        url = reverse("instagram:post_detail", kwargs={"id": post.id})

        # First request - should cache the response
        response1 = self.client.get(url)
        assert response1.status_code == status.HTTP_200_OK

        # Verify cache key exists
        cache_key = self._cache_key(url)
        cached_data = cache.get(cache_key)
        assert cached_data is not None

        # Second request - should use cache
        response2 = self.client.get(url)
        assert response2.status_code == status.HTTP_200_OK

        # Both responses should be identical
        assert response1.data == response2.data

    def test_cache_miss_on_first_request(self):
        """Test that first request doesn't find cache and creates it."""

        # Clear cache before test
        cache.clear()

        user = InstagramUserFactory(username="cachemissuser")
        post = PostFactory(user=user)

        url = reverse("instagram:post_detail", kwargs={"id": post.id})

        # Verify cache doesn't exist before request
        cache_key = self._cache_key(url)
        assert cache.get(cache_key) is None

        # Make request
        response = self.client.get(url)
        assert response.status_code == status.HTTP_200_OK

        # Verify cache now exists
        cached_data = cache.get(cache_key)
        assert cached_data is not None
        assert cached_data["id"] == post.id

    def test_cache_expires_after_ttl(self):
        """Test that cache expires after 30 seconds."""

        # Clear cache before test
        cache.clear()

        user = InstagramUserFactory(username="cachettluser")
        post = PostFactory(user=user)

        url = reverse("instagram:post_detail", kwargs={"id": post.id})
        cache_key = self._cache_key(url)

        # First request - creates cache
        response1 = self.client.get(url)
        assert response1.status_code == status.HTTP_200_OK

        # Verify cache exists
        assert cache.get(cache_key) is not None

        # Manually delete cache to simulate expiration
        cache.delete(cache_key)

        # Verify cache is gone
        assert cache.get(cache_key) is None

        # Second request should create new cache
        response2 = self.client.get(url)
        assert response2.status_code == status.HTTP_200_OK

        # Cache should exist again
        assert cache.get(cache_key) is not None

    def test_different_posts_have_different_cache_keys(self):
        """Test that different posts use different cache keys."""

        # Clear cache before test
        cache.clear()

        user = InstagramUserFactory(username="multipostuser")
        post1 = PostFactory(user=user)
        post2 = PostFactory(user=user)

        url1 = reverse("instagram:post_detail", kwargs={"id": post1.id})
        url2 = reverse("instagram:post_detail", kwargs={"id": post2.id})

        # Request both posts
        response1 = self.client.get(url1)
        response2 = self.client.get(url2)

        assert response1.status_code == status.HTTP_200_OK
        assert response2.status_code == status.HTTP_200_OK

        # Verify both have separate cache keys
        cache_key1 = self._cache_key(url1)
        cache_key2 = self._cache_key(url2)

        cached1 = cache.get(cache_key1)
        cached2 = cache.get(cache_key2)

        assert cached1 is not None
        assert cached2 is not None
        assert cached1["id"] == post1.id
        assert cached2["id"] == post2.id
        assert cached1["id"] != cached2["id"]

    def test_cache_contains_correct_data(self):
        """Test that cached data matches the actual response."""

        # Clear cache before test
        cache.clear()

        user = InstagramUserFactory(username="cachedatauser")
        post = PostFactory(user=user, caption="Test caption for caching")
        PostMediaFactory.create_batch(2, post=post)

        url = reverse("instagram:post_detail", kwargs={"id": post.id})
        cache_key = self._cache_key(url)

        # Make request to populate cache
        response = self.client.get(url)
        assert response.status_code == status.HTTP_200_OK

        # Get cached data
        cached_data = cache.get(cache_key)

        # Verify cached data matches response
        assert cached_data["id"] == post.id
        assert cached_data["caption"] == "Test caption for caching"
        assert cached_data["user"]["username"] == "cachedatauser"
        assert len(cached_data["media"]) == 2  # noqa: PLR2004

    def test_view_count_not_in_response(self):
        """Test that view_count is never exposed via the API."""
        post = PostFactory()

        url = reverse("instagram:post_detail", kwargs={"id": post.id})
        response = self.client.get(url)

        assert response.status_code == status.HTTP_200_OK
        assert "view_count" not in response.data

    @patch("instagram.views.posts.increment_post_view_count.delay")
    def test_first_view_triggers_increment_task(self, mock_delay):
        post = PostFactory()

        url = reverse("instagram:post_detail", kwargs={"id": post.id})
        self.client.get(url)

        mock_delay.assert_called_once_with(post.id)

    @patch("instagram.views.posts.increment_post_view_count.delay")
    def test_repeat_view_same_ip_does_not_trigger_again(self, mock_delay):
        post = PostFactory()

        url = reverse("instagram:post_detail", kwargs={"id": post.id})
        self.client.get(url)
        self.client.get(url)

        mock_delay.assert_called_once_with(post.id)

    @patch("instagram.views.posts.increment_post_view_count.delay")
    def test_view_from_different_ip_triggers_again_on_cache_hit(self, mock_delay):
        """Even though the second request is served from the 30s response
        cache, view tracking must still fire for a new IP."""
        post = PostFactory()

        url = reverse("instagram:post_detail", kwargs={"id": post.id})
        self.client.get(url, REMOTE_ADDR="1.1.1.1")
        self.client.get(url, REMOTE_ADDR="2.2.2.2")

        expected_call_count = 2
        assert mock_delay.call_count == expected_call_count

    @patch("instagram.views.posts.increment_post_view_count.delay")
    def test_404_does_not_trigger_increment(self, mock_delay):
        url = reverse(
            "instagram:post_detail",
            kwargs={"id": "9999999999999999999"},
        )

        response = self.client.get(url)

        assert response.status_code == status.HTTP_404_NOT_FOUND
        mock_delay.assert_not_called()


class PostSimilarViewTest(TestCase):
    """Test suite for PostSimilarView endpoint."""

    def setUp(self):
        """Set up test client and common test data."""
        # Rolled-back TestCase inserts stay in the HNSW graph and hurt recall.
        if connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                cursor.execute("REINDEX INDEX post_emb_halfvec_hnsw_idx")
        cache.clear()
        self.client = APIClient()

    def test_similar_posts_success(self):
        """Test successful retrieval of similar posts ordered by similarity."""
        user = InstagramUserFactory(username="testuser")

        # Create source post with embedding
        source_post = PostFactory(user=user, embedding=[0.1, 0.2, 0.3] * 512)

        # Create similar posts with embeddings
        PostFactory(
            user=user,
            embedding=[0.1, 0.2, 0.3] * 512,  # Very similar
        )
        PostFactory(
            user=user,
            embedding=[0.5, 0.6, 0.7] * 512,  # Less similar
        )

        url = reverse("instagram:post_similar", kwargs={"id": source_post.id})
        response = self.client.get(url)

        assert response.status_code == status.HTTP_200_OK
        assert "results" in response.data
        assert len(response.data["results"]) == 2  # noqa: PLR2004

    def test_similar_posts_pagination(self):
        """Test cursor pagination works correctly."""
        user = InstagramUserFactory(username="testuser")

        # Create source post with embedding
        source_post = PostFactory(user=user, embedding=[0.1, 0.2, 0.3] * 512)

        # Create 25 similar posts with embeddings
        for _ in range(25):
            PostFactory(user=user, embedding=[0.1, 0.2, 0.3] * 512)

        url = reverse("instagram:post_similar", kwargs={"id": source_post.id})
        response = self.client.get(url)

        assert response.status_code == status.HTTP_200_OK
        assert "results" in response.data
        assert "count" not in response.data
        assert "next" in response.data
        assert "previous" in response.data
        assert "cursor=" in response.data["next"]
        assert "page=" not in response.data["next"]
        assert len(response.data["results"]) == 20  # noqa: PLR2004 (default page size)

    def test_similar_posts_custom_page_size(self):
        """Test custom page_size parameter."""
        user = InstagramUserFactory(username="testuser")

        # Create source post with embedding
        source_post = PostFactory(user=user, embedding=[0.1, 0.2, 0.3] * 512)

        # Create 15 similar posts with embeddings
        for _ in range(15):
            PostFactory(user=user, embedding=[0.1, 0.2, 0.3] * 512)

        url = reverse("instagram:post_similar", kwargs={"id": source_post.id})
        response = self.client.get(url, {"page_size": 5})

        assert response.status_code == status.HTTP_200_OK
        assert len(response.data["results"]) == 5  # noqa: PLR2004

    def test_similar_posts_max_page_size(self):
        """Test that max page size is enforced (100)."""
        user = InstagramUserFactory(username="testuser")

        # Create source post with embedding
        source_post = PostFactory(user=user, embedding=[0.1, 0.2, 0.3] * 512)

        # Create 50 similar posts with embeddings
        for _ in range(50):
            PostFactory(user=user, embedding=[0.1, 0.2, 0.3] * 512)

        url = reverse("instagram:post_similar", kwargs={"id": source_post.id})
        response = self.client.get(url, {"page_size": 200})

        assert response.status_code == status.HTTP_200_OK
        # Should be limited to max_page_size of 100
        assert len(response.data["results"]) <= 100  # noqa: PLR2004

    def test_similar_posts_excludes_source_post(self):
        """Test that source post is not included in results."""
        user = InstagramUserFactory(username="testuser")

        # Create source post with embedding
        source_post = PostFactory(user=user, embedding=[0.1, 0.2, 0.3] * 512)

        # Create similar posts with embeddings
        for _ in range(5):
            PostFactory(user=user, embedding=[0.1, 0.2, 0.3] * 512)

        url = reverse("instagram:post_similar", kwargs={"id": source_post.id})
        response = self.client.get(url)

        assert response.status_code == status.HTTP_200_OK
        results = response.data["results"]

        # Verify source post is not in results
        result_ids = [post["id"] for post in results]
        assert source_post.id not in result_ids

    def test_similar_posts_only_with_embeddings(self):
        """Test that only posts with embeddings are returned."""
        user = InstagramUserFactory(username="testuser")

        # Create source post with embedding
        source_post = PostFactory(user=user, embedding=[0.1, 0.2, 0.3] * 512)

        # Create posts with embeddings
        PostFactory.create_batch(3, user=user, embedding=[0.1, 0.2, 0.3] * 512)

        # Create posts without embeddings
        PostFactory.create_batch(2, user=user, embedding=None)

        url = reverse("instagram:post_similar", kwargs={"id": source_post.id})
        response = self.client.get(url)

        assert response.status_code == status.HTTP_200_OK
        results = response.data["results"]
        assert len(results) == 3  # noqa: PLR2004

        # Verify all results have embeddings (not null)
        for post in results:
            # The embedding field is not exposed in serializer, but we know
            # only posts with embeddings should be returned
            assert post["id"] is not None

    def test_similar_posts_post_not_found(self):
        """Test handling of non-existent post ID."""
        url = reverse(
            "instagram:post_similar",
            kwargs={"id": "9999999999999999999"},
        )
        response = self.client.get(url)

        assert response.status_code == status.HTTP_200_OK
        # Should return empty results for non-existent post
        assert len(response.data["results"]) == 0

    def test_similar_posts_no_embedding(self):
        """Test handling of source post without embedding."""
        user = InstagramUserFactory(username="testuser")

        # Create source post WITHOUT embedding
        source_post = PostFactory(user=user, embedding=None)

        # Create posts with embeddings
        PostFactory.create_batch(3, user=user, embedding=[0.1, 0.2, 0.3] * 512)

        url = reverse("instagram:post_similar", kwargs={"id": source_post.id})
        response = self.client.get(url)

        assert response.status_code == status.HTTP_200_OK
        # Should return empty results when source post has no embedding
        assert len(response.data["results"]) == 0

    def test_similar_posts_no_other_posts_with_embeddings(self):
        """Test when no other posts have embeddings."""
        user = InstagramUserFactory(username="testuser")

        # Create source post with embedding
        source_post = PostFactory(user=user, embedding=[0.1, 0.2, 0.3] * 512)

        # Create posts without embeddings
        PostFactory.create_batch(3, user=user, embedding=None)

        url = reverse("instagram:post_similar", kwargs={"id": source_post.id})
        response = self.client.get(url)

        assert response.status_code == status.HTTP_200_OK
        # Should return empty results when no other posts have embeddings
        assert len(response.data["results"]) == 0

    def test_similar_posts_response_structure(self):
        """Test that response contains expected pagination structure."""
        user = InstagramUserFactory(username="testuser")

        # Create source post with embedding
        source_post = PostFactory(user=user, embedding=[0.1, 0.2, 0.3] * 512)

        # Create similar posts
        PostFactory.create_batch(5, user=user, embedding=[0.1, 0.2, 0.3] * 512)

        url = reverse("instagram:post_similar", kwargs={"id": source_post.id})
        response = self.client.get(url)

        assert response.status_code == status.HTTP_200_OK

        # Check cursor pagination structure
        assert "count" not in response.data
        assert "next" in response.data
        assert "previous" in response.data
        assert "results" in response.data

        # Check post structure
        results = response.data["results"]
        assert len(results) > 0

        first_post = results[0]
        expected_fields = {
            "id",
            "variant",
            "thumbnail",
            "blur_data_url",
            "width",
            "height",
            "caption",
            "updated_at",
            "media",
            "user",
        }
        assert set(first_post.keys()) == expected_fields
        assert set(first_post["user"].keys()) == {"username"}

    def test_similar_posts_unauthenticated_allowed(self):
        """Test unauthenticated access (IsAuthenticatedOrReadOnly)."""
        user = InstagramUserFactory(username="testuser")

        # Create source post with embedding
        source_post = PostFactory(user=user, embedding=[0.1, 0.2, 0.3] * 512)

        # Create similar posts
        PostFactory.create_batch(3, user=user, embedding=[0.1, 0.2, 0.3] * 512)

        url = reverse("instagram:post_similar", kwargs={"id": source_post.id})
        response = self.client.get(url)

        assert response.status_code == status.HTTP_200_OK

    def test_similar_posts_page_navigation(self):
        """Test navigating between pages via cursor links."""
        user = InstagramUserFactory(username="testuser")

        # Create source post with embedding
        source_post = PostFactory(user=user, embedding=[0.1, 0.2, 0.3] * 512)

        # Create 25 similar posts
        for _ in range(25):
            PostFactory(user=user, embedding=[0.1, 0.2, 0.3] * 512)

        url = reverse("instagram:post_similar", kwargs={"id": source_post.id})

        # Get first page
        response1 = self.client.get(url, {"page_size": 10})
        assert response1.status_code == status.HTTP_200_OK
        assert len(response1.data["results"]) == 10  # noqa: PLR2004
        assert response1.data["next"] is not None
        assert "cursor=" in response1.data["next"]
        assert "page=" not in response1.data["next"]
        assert response1.data["previous"] is None

        # Get second page via next cursor
        response2 = self.client.get(response1.data["next"])
        assert response2.status_code == status.HTTP_200_OK
        assert len(response2.data["results"]) == 10  # noqa: PLR2004
        assert response2.data["next"] is not None
        assert response2.data["previous"] is not None

        # Get third page via next cursor
        response3 = self.client.get(response2.data["next"])
        assert response3.status_code == status.HTTP_200_OK
        assert len(response3.data["results"]) == 5  # noqa: PLR2004
        assert response3.data["next"] is None

        # Navigate back via previous cursor
        back2 = self.client.get(response3.data["previous"])
        assert back2.status_code == status.HTTP_200_OK
        assert [p["id"] for p in back2.data["results"]] == [
            p["id"] for p in response2.data["results"]
        ]

    def test_similar_posts_from_multiple_users(self):
        """Test that similar posts from different users are returned."""
        user1 = InstagramUserFactory(username="user1")
        user2 = InstagramUserFactory(username="user2")

        # Create source post with embedding
        source_post = PostFactory(user=user1, embedding=[0.1, 0.2, 0.3] * 512)

        # Create similar posts from different users
        PostFactory.create_batch(2, user=user1, embedding=[0.1, 0.2, 0.3] * 512)
        PostFactory.create_batch(2, user=user2, embedding=[0.1, 0.2, 0.3] * 512)

        url = reverse("instagram:post_similar", kwargs={"id": source_post.id})
        response = self.client.get(url)

        assert response.status_code == status.HTTP_200_OK
        results = response.data["results"]
        assert len(results) == 4  # noqa: PLR2004

        # Verify we have posts from both users
        usernames = {post["user"]["username"] for post in results}
        assert "user1" in usernames
        assert "user2" in usernames

    def test_post_model_defines_halfvec_hnsw_index(self):
        """Post.Meta.indexes includes the halfvec HNSW index."""
        indexes = Post._meta.indexes  # noqa: SLF001
        hnsw_indexes = [idx for idx in indexes if isinstance(idx, HnswIndex)]
        assert len(hnsw_indexes) == 1
        assert hnsw_indexes[0].name == "post_emb_halfvec_hnsw_idx"

    def test_similar_posts_runs_no_count_query_and_skips_raw_data(self):
        """SimilarCursorPagination avoids COUNT(*) and lookup skips raw_data."""
        user = InstagramUserFactory(username="testuser")
        source_post = PostFactory(
            user=user,
            embedding=[0.1] * 1536,
            raw_data={"heavy": True},
        )
        PostFactory.create_batch(3, user=user, embedding=[0.2] * 1536)

        url = reverse("instagram:post_similar", kwargs={"id": source_post.id})
        with CaptureQueriesContext(connection) as ctx:
            response = self.client.get(url)

        assert response.status_code == status.HTTP_200_OK
        assert "count" not in response.data
        sqls = [q["sql"] for q in ctx.captured_queries]
        assert not any("COUNT(*)" in sql for sql in sqls)
        lookup_queries = [
            sql for sql in sqls if 'FROM "instagram_post"' in sql and "<->" not in sql
        ]
        assert len(lookup_queries) == 1
        assert '"raw_data"' not in lookup_queries[0].split(" FROM ", 1)[0]

    def test_similar_posts_ordering_by_distance(self):
        """Posts with closer embeddings appear before farther posts."""
        user = InstagramUserFactory(username="testuser")
        source_post = PostFactory(user=user, embedding=[0.0] * 1536)
        far_post = PostFactory(user=user, embedding=[1.0] * 1536)
        near_post = PostFactory(user=user, embedding=[0.05] * 1536)

        url = reverse("instagram:post_similar", kwargs={"id": source_post.id})
        response = self.client.get(url)

        assert response.status_code == status.HTTP_200_OK
        ids = [item["id"] for item in response.data["results"]]
        assert ids == [near_post.id, far_post.id]

    def test_similar_posts_pagination_edge_cases(self):
        """Invalid, out-of-range, and capped cursors return 404 or proper links."""
        user = InstagramUserFactory(username="testuser")
        source_post = PostFactory(user=user, embedding=[0.1] * 1536)
        for _ in range(25):
            PostFactory(user=user, embedding=[0.2] * 1536)

        def _cursor(raw: str) -> str:
            return urlsafe_b64encode(raw.encode("ascii")).rstrip(b"=").decode("ascii")

        url = reverse("instagram:post_similar", kwargs={"id": source_post.id})
        empty_cursor = self.client.get(url, {"cursor": ""})
        assert empty_cursor.status_code == status.HTTP_200_OK
        assert len(empty_cursor.data["results"]) == 20  # noqa: PLR2004

        for bad_cursor in (
            "abc",
            "!!!",
            "🚀",
            "bz0yMA=",
            _cursor("foo"),
            _cursor("o=0"),
            _cursor("o=-1"),
            _cursor("o=00020"),
            _cursor("o=20&"),
            _cursor("o=20&r=1"),
            _cursor("o=200"),
            _cursor("o=40"),
        ):
            resp = self.client.get(url, {"cursor": bad_cursor})
            assert resp.status_code == status.HTTP_404_NOT_FOUND

        missing_url = reverse(
            "instagram:post_similar",
            kwargs={"id": "9999999999999999999"},
        )
        assert (
            self.client.get(missing_url, {"cursor": _cursor("o=20")}).status_code
            == status.HTTP_404_NOT_FOUND
        )

        page1 = self.client.get(url, {"page_size": 10})
        page2 = self.client.get(page1.data["next"])
        assert page2.status_code == status.HTTP_200_OK
        assert "cursor=" not in page2.data["previous"]

        page3 = self.client.get(page2.data["next"])
        assert page3.status_code == status.HTTP_200_OK
        assert "cursor=" in page3.data["previous"]

    def test_similar_posts_max_results_cap(self):
        """Pagination caps total reachable results at max_results (200)."""
        user = InstagramUserFactory(username="testuser")
        source_post = PostFactory(user=user, embedding=[0.1] * 1536)
        for i in range(205):
            PostFactory(
                user=user,
                embedding=[float(i + 1) / 1000.0] + [0.0] * 1535,
            )

        url = reverse("instagram:post_similar", kwargs={"id": source_post.id})
        page1 = self.client.get(url, {"page_size": 100})
        assert page1.status_code == status.HTTP_200_OK
        assert len(page1.data["results"]) == 100  # noqa: PLR2004
        assert page1.data["next"] is not None

        page2 = self.client.get(page1.data["next"])
        assert page2.status_code == status.HTTP_200_OK
        assert len(page2.data["results"]) == 100  # noqa: PLR2004
        assert page2.data["next"] is None

        at_cap = urlsafe_b64encode(b"o=200").rstrip(b"=").decode("ascii")
        page3 = self.client.get(url, {"cursor": at_cap, "page_size": 100})
        assert page3.status_code == status.HTTP_404_NOT_FOUND

    def test_similar_posts_over_40_distinct_embeddings(self):
        """Paging beyond ef_search=40 returns all distinct posts without duplicates."""
        user = InstagramUserFactory(username="testuser")
        source_post = PostFactory(user=user, embedding=[0.0] * 1536)
        for i in range(1, 61):
            PostFactory(
                user=user,
                embedding=[float(i) / 100.0] + [0.0] * 1535,
            )

        url = reverse("instagram:post_similar", kwargs={"id": source_post.id})

        page_39 = self.client.get(url, {"page_size": 39})
        assert page_39.status_code == status.HTTP_200_OK
        assert len(page_39.data["results"]) == 39  # noqa: PLR2004
        assert page_39.data["next"] is not None

        seen_ids = []
        next_url = f"{url}?page_size=20"
        for _ in range(3):
            resp = self.client.get(next_url)
            assert resp.status_code == status.HTTP_200_OK
            seen_ids.extend(item["id"] for item in resp.data["results"])
            next_url = resp.data["next"]

        assert next_url is None
        assert len(seen_ids) == 60  # noqa: PLR2004
        assert len(set(seen_ids)) == 60  # noqa: PLR2004

    def test_similar_posts_over_40_identical_embeddings(self):
        """Paging through >40 tied embeddings yields deterministic PK order."""
        user = InstagramUserFactory(username="testuser")
        source_post = PostFactory(user=user, embedding=[0.0] * 1536)
        tied_ids = sorted(
            PostFactory(user=user, embedding=[0.1] * 1536).id for _ in range(60)
        )
        for i in range(10):
            PostFactory(
                user=user,
                embedding=[float(i + 5)] + [0.0] * 1535,
            )

        url = reverse("instagram:post_similar", kwargs={"id": source_post.id})

        seen_ids = []
        next_url = f"{url}?page_size=20"
        for _ in range(3):
            resp = self.client.get(next_url)
            assert resp.status_code == status.HTTP_200_OK
            seen_ids.extend(item["id"] for item in resp.data["results"])
            next_url = resp.data["next"]

        assert seen_ids == tied_ids

    def test_similar_posts_uses_hnsw_index_explain(self):
        """The similarity queryset can use post_emb_halfvec_hnsw_idx."""
        qs = (
            Post.objects.filter(embedding__isnull=False)
            .defer("raw_data", "embedding")
            .exclude(id="missing")
            .order_by(
                L2Distance(
                    Cast("embedding", HalfVectorField(dimensions=1536)),
                    [0.1] * 1536,
                ),
                "id",
            )[:21]
        )
        sql, params = qs.query.sql_with_params()
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("SET LOCAL enable_seqscan = off")
            cursor.execute(f"EXPLAIN {sql}", params)
            plan = "\n".join(row[0] for row in cursor.fetchall())

        assert "post_emb_halfvec_hnsw_idx" in plan


class PostViewCountOrderingTest(TestCase):
    """Tests for view_count ordering on PostListView."""

    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.url = reverse("instagram:post_list")

    def _decode_raw_cursor(self, url: str) -> str:
        cursor = parse.parse_qs(parse.urlparse(url).query)["cursor"][0]
        padded = cursor + ("=" * (-len(cursor) % 4))
        return b64decode(padded.encode("ascii"), altchars=b"-_").decode("ascii")

    def test_ordering_desc_and_asc_with_tiebreakers(self):
        """Primary view_count ordering uses post_created_at then pk as tie-breakers."""
        now = timezone.now()
        older = PostFactory(
            id="aaa",
            view_count=5,
            post_created_at=now - timedelta(days=1),
        )
        newer_low = PostFactory(id="bbb", view_count=5, post_created_at=now)
        newer_high = PostFactory(id="ccc", view_count=5, post_created_at=now)
        top = PostFactory(
            id="ddd",
            view_count=42,
            post_created_at=now - timedelta(days=5),
        )
        zero = PostFactory(id="eee", view_count=0, post_created_at=now)

        resp_desc = self.client.get(self.url, {"ordering": "-view_count"})
        assert resp_desc.status_code == status.HTTP_200_OK
        assert [p["id"] for p in resp_desc.data["results"]] == [
            top.id,
            newer_high.id,
            newer_low.id,
            older.id,
            zero.id,
        ]
        assert all("view_count" not in p for p in resp_desc.data["results"])

        cache.clear()
        resp_asc = self.client.get(self.url, {"ordering": "view_count"})
        assert resp_asc.status_code == status.HTTP_200_OK
        assert [p["id"] for p in resp_asc.data["results"]] == [
            zero.id,
            older.id,
            newer_low.id,
            newer_high.id,
            top.id,
        ]

    def test_all_zero_view_count_and_empty_db(self):
        """Handles empty tables and all-zero view counts cleanly."""
        empty_resp = self.client.get(self.url, {"ordering": "-view_count"})
        assert empty_resp.status_code == status.HTTP_200_OK
        assert empty_resp.data["results"] == []
        assert empty_resp.data["next"] is None
        assert empty_resp.data["previous"] is None

        cache.clear()
        now = timezone.now()
        older = PostFactory(view_count=0, post_created_at=now - timedelta(hours=2))
        newer = PostFactory(view_count=0, post_created_at=now)
        resp = self.client.get(self.url, {"ordering": "-view_count"})
        assert [p["id"] for p in resp.data["results"]] == [newer.id, older.id]

    def test_invalid_and_compound_ordering_edge_cases(self):
        """Handles whitespace, invalid tokens, duplicates, and secondary view_count."""
        p_low = PostFactory(view_count=1)
        p_high = PostFactory(view_count=9)

        for raw_ordering in (
            " -view_count ",
            "-view_count,invalid",
            "-view_count,post_created_at",
        ):
            cache.clear()
            resp = self.client.get(self.url, {"ordering": raw_ordering})
            assert resp.status_code == status.HTTP_200_OK
            assert [p["id"] for p in resp.data["results"]] == [p_high.id, p_low.id]

        # Secondary view_count keeps standard keyset cursor mode.
        cache.clear()
        resp_secondary = self.client.get(
            self.url,
            {"ordering": "-post_created_at,-view_count", "page_size": 1},
        )
        assert resp_secondary.status_code == status.HTTP_200_OK
        raw_cursor = self._decode_raw_cursor(resp_secondary.data["next"])
        assert not raw_cursor.startswith("vo=")

    def test_pagination_navigation_cap_and_empty_page_after_delete(self):
        """Traverses opaque vo= cursors, enforces cap, and returns 200 after delete."""
        posts = [PostFactory(view_count=i) for i in range(5)]
        expected_ids = [p.id for p in reversed(posts)]

        page1 = self.client.get(self.url, {"ordering": "-view_count", "page_size": 2})
        assert page1.status_code == status.HTTP_200_OK
        assert page1.data["previous"] is None
        assert [p["id"] for p in page1.data["results"]] == expected_ids[:2]
        assert self._decode_raw_cursor(page1.data["next"]) == "vo=2"

        page2 = self.client.get(page1.data["next"])
        assert page2.status_code == status.HTTP_200_OK
        assert [p["id"] for p in page2.data["results"]] == expected_ids[2:4]
        assert "cursor=" not in page2.data["previous"]

        page3 = self.client.get(page2.data["next"])
        assert page3.status_code == status.HTTP_200_OK
        assert [p["id"] for p in page3.data["results"]] == expected_ids[4:]
        assert page3.data["next"] is None
        assert self._decode_raw_cursor(page3.data["previous"]) == "vo=2"

        # Deleting remaining rows before following a valid next link yields 200 empty.
        cache.clear()
        next_url = page2.data["next"]
        Post.objects.filter(id=expected_ids[4]).delete()
        deleted_resp = self.client.get(next_url)
        assert deleted_resp.status_code == status.HTTP_200_OK
        assert deleted_resp.data["results"] == []
        assert deleted_resp.data["next"] is None
        assert deleted_resp.data["previous"] is not None

        # Max results cap rejects offsets >= 200.
        cap = PostCursorPagination.view_count_max_results
        at_cap = (
            urlsafe_b64encode(f"vo={cap}".encode("ascii")).rstrip(b"=").decode("ascii")
        )
        resp_cap = self.client.get(
            self.url,
            {"ordering": "-view_count", "cursor": at_cap},
        )
        assert resp_cap.status_code == status.HTTP_404_NOT_FOUND

        for bad in ("not-base64!!!", "dm89NQ==", "dm89MA", "dm89LTE"):
            resp_bad = self.client.get(
                self.url,
                {"ordering": "-view_count", "cursor": bad},
            )
            assert resp_bad.status_code == status.HTTP_404_NOT_FOUND

    def test_cross_mode_cursor_rejection(self):
        """Rejects vo= cursors on default mode and DRF cursors on view_count mode."""
        PostFactory.create_batch(3)
        vo_5 = urlsafe_b64encode(b"vo=5").rstrip(b"=").decode("ascii")
        vo_123 = urlsafe_b64encode(b"vo=123").decode("ascii")
        drf_o5 = urlsafe_b64encode(b"o=5").rstrip(b"=").decode("ascii")
        drf_p = urlsafe_b64encode(b"p=10").decode("ascii")

        for token in (vo_5, vo_123):
            resp = self.client.get(self.url, {"cursor": token})
            assert resp.status_code == status.HTTP_404_NOT_FOUND

        for token in (drf_o5, drf_p):
            resp = self.client.get(
                self.url,
                {"ordering": "-view_count", "cursor": token},
            )
            assert resp.status_code == status.HTTP_404_NOT_FOUND

    def test_combined_with_filters_and_search(self):
        """Combines view_count ordering with user, variant, and search filters."""
        user = InstagramUserFactory(username="popularpostuser")
        other = InstagramUserFactory(username="otherpostuser")
        PostFactory(
            user=other,
            variant=Post.POST_VARIANT_VIDEO,
            caption="needle",
            view_count=99,
        )
        low = PostFactory(
            user=user,
            variant=Post.POST_VARIANT_VIDEO,
            caption="needle",
            view_count=2,
        )
        high = PostFactory(
            user=user,
            variant=Post.POST_VARIANT_VIDEO,
            caption="needle",
            view_count=8,
        )
        PostFactory(
            user=user,
            variant=Post.POST_VARIANT_NORMAL,
            caption="needle",
            view_count=50,
        )

        resp = self.client.get(
            self.url,
            {
                "ordering": "-view_count",
                "user": str(user.uuid),
                "variant": Post.POST_VARIANT_VIDEO,
                "search": "needle",
            },
        )
        assert resp.status_code == status.HTTP_200_OK
        assert [p["id"] for p in resp.data["results"]] == [high.id, low.id]

    def test_two_step_query_omits_joins_and_view_count_select(self):
        """Step 1 skips user join and PostMedia subquery; Step 2 stays lean."""
        user = InstagramUserFactory(raw_api_data={"big": "data"})
        post = PostFactory(
            user=user,
            view_count=10,
            raw_data={"big": "post"},
            moderation_result={"flagged": False},
            embedding=[0.1] * 1536,
        )
        PostMediaFactory(post=post, media="posts/test.mp4")

        with CaptureQueriesContext(connection) as ctx:
            resp = self.client.get(self.url, {"ordering": "-view_count"})

        assert resp.status_code == status.HTTP_200_OK
        expected_queries = 2
        assert len(ctx.captured_queries) == expected_queries
        step1_sql = ctx.captured_queries[0]["sql"]
        step2_sql = ctx.captured_queries[1]["sql"]
        assert '"instagram_user"' not in step1_sql
        assert '"instagram_postmedia"' not in step1_sql
        assert '"view_count"' not in step1_sql.split(" FROM ", 1)[0]
        assert '"view_count"' not in step2_sql.split(" FROM ", 1)[0]
        for col in (
            '"raw_data"',
            '"raw_api_data"',
            '"moderation_result"',
            '"embedding"',
        ):
            assert col not in step2_sql

    def test_canonical_cache_key_and_dynamic_ttl(self):
        """Ignores unknown params and caches view_count sorting for 300s vs 30s."""
        PostFactory(view_count=3)

        with patch("instagram.views.mixins.cache.set", wraps=cache.set) as mock_set:
            resp_default = self.client.get(self.url, {"page_size": 5})
            assert resp_default.status_code == status.HTTP_200_OK
            assert mock_set.call_args.args[2] == 30  # noqa: PLR2004

        cache.clear()
        with patch("instagram.views.mixins.cache.set", wraps=cache.set) as mock_set:
            resp1 = self.client.get(
                self.url,
                {"ordering": "-view_count,invalid", "_": "1"},
            )
            assert resp1.status_code == status.HTTP_200_OK
            assert mock_set.call_args.args[2] == 300  # noqa: PLR2004

        with CaptureQueriesContext(connection) as ctx:
            resp2 = self.client.get(
                self.url,
                {"ordering": "-view_count,invalid", "_": "2"},
            )
        assert resp2.status_code == status.HTTP_200_OK
        assert len(ctx.captured_queries) == 0

    def test_openapi_schema_documents_ordering(self):
        """GET /schema/ documents ordering param on /instagram/posts/."""
        schema_resp = self.client.get(reverse("api-schema"), {"format": "json"})
        assert schema_resp.status_code == status.HTTP_200_OK
        schema = schema_resp.json()
        params = schema["paths"]["/instagram/posts/"]["get"]["parameters"]
        ordering_param = next(p for p in params if p["name"] == "ordering")
        assert "view_count" in ordering_param["description"]

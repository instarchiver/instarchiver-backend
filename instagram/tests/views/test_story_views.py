import hashlib
import json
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
from django.test import TransactionTestCase
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from pgvector.django import HalfVectorField
from pgvector.django import HnswIndex
from pgvector.django import L2Distance
from rest_framework import status
from rest_framework.test import APIClient

from instagram.models import Story
from instagram.paginations import SimilarCursorPagination
from instagram.paginations import StoryCursorPagination
from instagram.tests.factories import InstagramUserFactory
from instagram.tests.factories import StoryFactory


class StoryListViewTest(TestCase):
    """Test suite for StoryListView endpoint."""

    def setUp(self):
        """Set up test client and common test data."""
        cache.clear()
        self.client = APIClient()
        self.url = reverse("instagram:story_list")

    def test_list_stories_success(self):
        """Test successful retrieval of stories list."""
        expected_count = 5
        StoryFactory.create_batch(expected_count)

        response = self.client.get(self.url)

        assert response.status_code == status.HTTP_200_OK
        assert "results" in response.data
        assert len(response.data["results"]) == expected_count

    def test_list_stories_unauthenticated_allowed(self):
        """Test unauthenticated access (IsAuthenticatedOrReadOnly)."""
        StoryFactory.create_batch(3)

        response = self.client.get(self.url)

        assert response.status_code == status.HTTP_200_OK

    def test_list_stories_pagination(self):
        """Test that pagination works correctly with cursor pagination."""
        # Create stories to test pagination
        total_stories = 15
        StoryFactory.create_batch(total_stories)

        response = self.client.get(self.url)

        assert response.status_code == status.HTTP_200_OK
        assert "results" in response.data
        assert "next" in response.data
        assert "previous" in response.data
        assert len(response.data["results"]) == total_stories

    def test_list_stories_with_page_size_param(self):
        """Test custom page size parameter."""
        custom_page_size = 5
        StoryFactory.create_batch(10)

        response = self.client.get(self.url, {"page_size": custom_page_size})

        assert response.status_code == status.HTTP_200_OK
        assert len(response.data["results"]) == custom_page_size

    def test_list_stories_max_page_size(self):
        """Test that max page size is enforced (100)."""
        max_page_size = 100
        StoryFactory.create_batch(50)

        response = self.client.get(self.url, {"page_size": 200})

        assert response.status_code == status.HTTP_200_OK
        assert len(response.data["results"]) <= max_page_size

    def test_list_stories_ordering_default(self):
        """Test default ordering by created_at descending."""
        StoryFactory.create_batch(5)

        response = self.client.get(self.url)

        assert response.status_code == status.HTTP_200_OK
        results = response.data["results"]

        # Most recent story should be first
        created_at_values = [story["created_at"] for story in results]
        assert created_at_values == sorted(created_at_values, reverse=True)

    def test_response_structure(self):
        """Test that the response contains expected fields."""
        StoryFactory()

        response = self.client.get(self.url)

        assert response.status_code == status.HTTP_200_OK
        results = response.data["results"]
        assert len(results) > 0

        first_story = results[0]
        expected_fields = [
            "story_id",
            "user",
            "thumbnail",
            "blur_data_url",
            "media",
            "is_flagged",
            "created_at",
            "story_created_at",
        ]

        for field in expected_fields:
            assert field in first_story, f"Field '{field}' missing from response"

    def test_is_flagged_false_by_default(self):
        """Test that is_flagged defaults to False for new stories."""
        StoryFactory(is_flagged=False)

        response = self.client.get(self.url)

        assert response.status_code == status.HTTP_200_OK
        first_story = response.data["results"][0]
        assert first_story["is_flagged"] is False

    def test_is_flagged_true_for_flagged_story(self):
        """Test that is_flagged is True for flagged stories."""
        StoryFactory(is_flagged=True)

        response = self.client.get(self.url)

        assert response.status_code == status.HTTP_200_OK
        first_story = response.data["results"][0]
        assert first_story["is_flagged"] is True

    def test_nested_user_structure(self):
        """Test that nested user object contains expected fields."""
        user = InstagramUserFactory(username="testuser")
        StoryFactory(user=user)

        response = self.client.get(self.url)

        assert response.status_code == status.HTTP_200_OK
        results = response.data["results"]
        assert len(results) > 0

        first_story = results[0]
        user_data = first_story["user"]

        expected_user_fields = [
            "uuid",
            "instagram_id",
            "username",
            "full_name",
            "profile_picture",
            "biography",
            "is_private",
            "is_verified",
            "media_count",
            "follower_count",
            "following_count",
            "allow_auto_update_stories",
            "allow_auto_update_profile",
            "created_at",
            "updated_at",
            "api_updated_at",
            "has_stories",
            "has_history",
        ]

        for field in expected_user_fields:
            assert field in user_data, f"Field '{field}' missing from user data"

    def test_user_has_stories_annotation(self):
        """Test that user's has_stories annotation is correct."""
        user = InstagramUserFactory(username="storyuser")
        StoryFactory(user=user)

        response = self.client.get(self.url)

        assert response.status_code == status.HTTP_200_OK
        results = response.data["results"]
        assert len(results) > 0

        first_story = results[0]
        assert first_story["user"]["has_stories"] is True

    def test_user_has_history_annotation(self):
        """Test that user's has_history annotation is correct."""
        user = InstagramUserFactory(username="historyuser", full_name="Original Name")
        user.full_name = "Updated Name"
        user.save()

        StoryFactory(user=user)

        response = self.client.get(self.url)

        assert response.status_code == status.HTTP_200_OK
        results = response.data["results"]
        assert len(results) > 0

        first_story = results[0]
        assert first_story["user"]["has_history"] is True

    def test_empty_list(self):
        """Test response when no stories exist."""
        response = self.client.get(self.url)

        assert response.status_code == status.HTTP_200_OK
        assert "results" in response.data
        assert len(response.data["results"]) == 0

    def test_cursor_pagination_next_page(self):
        """Test navigating to the next page using cursor pagination."""
        page_size = 10
        StoryFactory.create_batch(15)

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
        # Second page should have remaining 5 stories (15 total - 10 from first page)
        assert len(response.data["results"]) == 5  # noqa: PLR2004

    def test_stories_from_multiple_users(self):
        """Test that stories from multiple users are returned correctly."""
        user1 = InstagramUserFactory(username="user1")
        user2 = InstagramUserFactory(username="user2")

        StoryFactory.create_batch(3, user=user1)
        StoryFactory.create_batch(2, user=user2)

        response = self.client.get(self.url)

        assert response.status_code == status.HTTP_200_OK
        results = response.data["results"]
        assert len(results) == 5  # noqa: PLR2004

        # Verify we have stories from both users
        usernames = {story["user"]["username"] for story in results}
        assert "user1" in usernames
        assert "user2" in usernames

    def test_story_with_same_user_multiple_times(self):
        """Test that the same user appears correctly in multiple stories."""
        user = InstagramUserFactory(username="multiuser")
        StoryFactory.create_batch(3, user=user)

        response = self.client.get(self.url)

        assert response.status_code == status.HTTP_200_OK
        results = response.data["results"]
        assert len(results) == 3  # noqa: PLR2004

        # All stories should have the same user
        for story in results:
            assert story["user"]["username"] == "multiuser"
            assert story["user"]["uuid"] == str(user.uuid)

    def test_search_by_username(self):
        """Test searching stories by user's username."""
        user1 = InstagramUserFactory(username="johndoe")
        user2 = InstagramUserFactory(username="janedoe")
        user3 = InstagramUserFactory(username="alice")

        StoryFactory.create_batch(2, user=user1)
        StoryFactory.create_batch(2, user=user2)
        StoryFactory.create_batch(1, user=user3)

        response = self.client.get(self.url, {"search": "doe"})

        assert response.status_code == status.HTTP_200_OK
        results = response.data["results"]
        assert len(results) == 4  # noqa: PLR2004

        # All results should be from users with "doe" in username
        usernames = {story["user"]["username"] for story in results}
        assert usernames == {"johndoe", "janedoe"}

    def test_search_by_full_name(self):
        """Test searching stories by user's full name."""
        user1 = InstagramUserFactory(username="user1", full_name="John Smith")
        user2 = InstagramUserFactory(username="user2", full_name="Jane Smith")
        user3 = InstagramUserFactory(username="user3", full_name="Bob Johnson")

        StoryFactory.create_batch(2, user=user1)
        StoryFactory.create_batch(2, user=user2)
        StoryFactory.create_batch(1, user=user3)

        response = self.client.get(self.url, {"search": "Smith"})

        assert response.status_code == status.HTTP_200_OK
        results = response.data["results"]
        assert len(results) == 4  # noqa: PLR2004

        # All results should be from users with "Smith" in full_name
        full_names = {story["user"]["full_name"] for story in results}
        assert full_names == {"John Smith", "Jane Smith"}

    def test_search_by_biography(self):
        """Test searching stories by user's biography."""
        user1 = InstagramUserFactory(
            username="user1",
            biography="I love photography and travel",
        )
        user2 = InstagramUserFactory(
            username="user2",
            biography="Photography enthusiast",
        )
        user3 = InstagramUserFactory(username="user3", biography="Food blogger")

        StoryFactory.create_batch(2, user=user1)
        StoryFactory.create_batch(2, user=user2)
        StoryFactory.create_batch(1, user=user3)

        response = self.client.get(self.url, {"search": "photography"})

        assert response.status_code == status.HTTP_200_OK
        results = response.data["results"]
        assert len(results) == 4  # noqa: PLR2004

        # All results should be from users with "photography" in biography
        usernames = {story["user"]["username"] for story in results}
        assert usernames == {"user1", "user2"}

    def test_search_case_insensitive(self):
        """Test that search is case-insensitive."""
        user = InstagramUserFactory(username="TestUser", full_name="Test User")
        StoryFactory.create_batch(2, user=user)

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
        StoryFactory.create_batch(2, user=user)

        response = self.client.get(self.url, {"search": "nonexistent"})

        assert response.status_code == status.HTTP_200_OK
        assert len(response.data["results"]) == 0

    def test_search_partial_match(self):
        """Test that search works with partial matches."""
        user = InstagramUserFactory(username="photography_lover")
        StoryFactory.create_batch(2, user=user)

        response = self.client.get(self.url, {"search": "photo"})

        assert response.status_code == status.HTTP_200_OK
        assert len(response.data["results"]) == 2  # noqa: PLR2004

    def test_filter_by_user(self):
        """Test filtering stories by specific user."""
        user1 = InstagramUserFactory(username="user1")
        user2 = InstagramUserFactory(username="user2")

        StoryFactory.create_batch(3, user=user1)
        StoryFactory.create_batch(2, user=user2)

        response = self.client.get(self.url, {"user": str(user1.uuid)})

        assert response.status_code == status.HTTP_200_OK
        results = response.data["results"]
        assert len(results) == 3  # noqa: PLR2004

        # All results should be from user1
        for story in results:
            assert story["user"]["uuid"] == str(user1.uuid)
            assert story["user"]["username"] == "user1"

    def test_filter_by_user_no_stories(self):
        """Test filtering by user who has no stories."""
        user1 = InstagramUserFactory(username="user1")
        user2 = InstagramUserFactory(username="user2")

        StoryFactory.create_batch(3, user=user1)

        response = self.client.get(self.url, {"user": str(user2.uuid)})

        assert response.status_code == status.HTTP_200_OK
        assert len(response.data["results"]) == 0

    def test_filter_by_invalid_user_uuid(self):
        """Test filtering with invalid user UUID."""
        StoryFactory.create_batch(2)

        response = self.client.get(self.url, {"user": "invalid-uuid"})

        # Should return 400 or empty results depending on DjangoFilterBackend config
        # Typically returns empty results for invalid UUID
        assert response.status_code in [status.HTTP_200_OK, status.HTTP_400_BAD_REQUEST]

    def test_combined_search_and_filter(self):
        """Test using search and filter together."""
        user1 = InstagramUserFactory(username="johndoe", full_name="John Doe")
        user2 = InstagramUserFactory(username="janedoe", full_name="Jane Doe")
        user3 = InstagramUserFactory(username="bobsmith", full_name="Bob Smith")

        StoryFactory.create_batch(2, user=user1)
        StoryFactory.create_batch(2, user=user2)
        StoryFactory.create_batch(1, user=user3)

        # Search for "doe" and filter by user1
        response = self.client.get(
            self.url,
            {"search": "doe", "user": str(user1.uuid)},
        )

        assert response.status_code == status.HTTP_200_OK
        results = response.data["results"]
        assert len(results) == 2  # noqa: PLR2004

        # All results should be from user1 and match "doe"
        for story in results:
            assert story["user"]["uuid"] == str(user1.uuid)
            assert "doe" in story["user"]["username"].lower()

    def test_search_with_pagination(self):
        """Test search functionality works with pagination."""
        user = InstagramUserFactory(username="searchuser")
        StoryFactory.create_batch(15, user=user)

        response = self.client.get(self.url, {"search": "searchuser", "page_size": 10})

        assert response.status_code == status.HTTP_200_OK
        assert len(response.data["results"]) == 10  # noqa: PLR2004
        assert response.data["next"] is not None

    def test_filter_with_pagination(self):
        """Test filter functionality works with pagination."""
        user = InstagramUserFactory(username="filteruser")
        StoryFactory.create_batch(15, user=user)

        response = self.client.get(
            self.url,
            {"user": str(user.uuid), "page_size": 10},
        )

        assert response.status_code == status.HTTP_200_OK
        assert len(response.data["results"]) == 10  # noqa: PLR2004
        assert response.data["next"] is not None

    def _make_cache_key(self, params: dict) -> str:
        """Helper to replicate build_canonical_cache_key for StoryListView."""
        normalized = sorted(
            (k, v if isinstance(v, list) else [str(v)]) for k, v in params.items()
        )
        key_source = json.dumps([f"http://testserver{self.url}", normalized])
        md5_hash = hashlib.md5(key_source.encode(), usedforsecurity=False).hexdigest()
        return "story_list_" + md5_hash

    @override_settings(ALLOWED_HOSTS=["*"], USE_X_FORWARDED_HOST=True)
    def test_cache_is_not_shared_across_hosts(self):
        """A forged host must not put its pagination links in other hosts' cache."""
        StoryFactory.create_batch(3)

        forged = self.client.get(
            self.url,
            {"page_size": 1},
            headers={"x-forwarded-host": "evil.example"},
        )
        assert "evil.example" in forged.data["next"]

        response = self.client.get(self.url, {"page_size": 1})
        assert "evil.example" not in response.data["next"]

    def test_cache_miss_on_first_request(self):
        """Test that first request doesn't find cache and creates it."""
        cache.clear()
        StoryFactory.create_batch(3)

        cache_key = self._make_cache_key({})
        assert cache.get(cache_key) is None

        response = self.client.get(self.url)
        assert response.status_code == status.HTTP_200_OK

        cached_data = cache.get(cache_key)
        assert cached_data is not None

    def test_cache_hit_on_second_request(self):
        """Test that second request to same URL uses cache."""
        cache.clear()
        StoryFactory.create_batch(3)

        response1 = self.client.get(self.url)
        assert response1.status_code == status.HTTP_200_OK

        cache_key = self._make_cache_key({})
        assert cache.get(cache_key) is not None

        response2 = self.client.get(self.url)
        assert response2.status_code == status.HTTP_200_OK

        assert response1.data == response2.data

    def test_cache_expires_after_ttl(self):
        """Test that cache is regenerated after manual expiration."""
        cache.clear()
        StoryFactory.create_batch(3)

        cache_key = self._make_cache_key({})

        response1 = self.client.get(self.url)
        assert response1.status_code == status.HTTP_200_OK
        assert cache.get(cache_key) is not None

        cache.delete(cache_key)
        assert cache.get(cache_key) is None

        response2 = self.client.get(self.url)
        assert response2.status_code == status.HTTP_200_OK
        assert cache.get(cache_key) is not None

    def test_different_query_params_have_different_cache_keys(self):
        """Test that different query params produce separate cache entries."""
        cache.clear()
        user1 = InstagramUserFactory(username="cacheuser1")
        user2 = InstagramUserFactory(username="cacheuser2")
        StoryFactory.create_batch(2, user=user1)
        StoryFactory.create_batch(2, user=user2)

        response_all = self.client.get(self.url)
        response_user1 = self.client.get(self.url, {"user": str(user1.uuid)})

        assert response_all.status_code == status.HTTP_200_OK
        assert response_user1.status_code == status.HTTP_200_OK

        cache_key_all = self._make_cache_key({})
        cache_key_user1 = self._make_cache_key({"user": [str(user1.uuid)]})

        assert cache_key_all != cache_key_user1
        assert cache.get(cache_key_all) is not None
        assert cache.get(cache_key_user1) is not None

        # Filtered response should have fewer results than unfiltered
        assert len(response_user1.data["results"]) < len(response_all.data["results"])

    def test_cache_contains_correct_data(self):
        """Test that cached data matches the actual response."""
        cache.clear()
        user = InstagramUserFactory(username="cachedatauser")
        StoryFactory.create_batch(2, user=user)

        cache_key = self._make_cache_key({})

        response = self.client.get(self.url)
        assert response.status_code == status.HTTP_200_OK

        cached_data = cache.get(cache_key)
        assert cached_data is not None
        assert cached_data["results"] == list(response.data["results"])


class StoryDetailViewTest(TestCase):
    """Test suite for StoryDetailView endpoint."""

    def setUp(self):
        """Set up test client and common test data."""
        cache.clear()
        self.client = APIClient()

    def test_retrieve_story_success(self):
        """Test successful retrieval of a single story."""
        user = InstagramUserFactory(username="testuser")
        story = StoryFactory(user=user)

        url = reverse("instagram:story_detail", kwargs={"story_id": story.story_id})
        response = self.client.get(url)

        assert response.status_code == status.HTTP_200_OK
        assert response.data["story_id"] == story.story_id

    def test_retrieve_story_not_found(self):
        """Test retrieving a non-existent story returns 404."""
        url = reverse(
            "instagram:story_detail",
            kwargs={"story_id": "9999999999999999999"},
        )
        response = self.client.get(url)

        assert response.status_code == status.HTTP_404_NOT_FOUND

    def test_retrieve_story_unauthenticated_allowed(self):
        """Test unauthenticated access (IsAuthenticatedOrReadOnly)."""
        story = StoryFactory()

        url = reverse("instagram:story_detail", kwargs={"story_id": story.story_id})
        response = self.client.get(url)

        assert response.status_code == status.HTTP_200_OK

    def test_response_structure(self):
        """Test that the response contains expected fields."""
        story = StoryFactory()

        url = reverse("instagram:story_detail", kwargs={"story_id": story.story_id})
        response = self.client.get(url)

        assert response.status_code == status.HTTP_200_OK

        expected_fields = [
            "story_id",
            "user",
            "thumbnail",
            "blur_data_url",
            "media",
            "is_flagged",
            "created_at",
            "story_created_at",
        ]

        for field in expected_fields:
            assert field in response.data, f"Field '{field}' missing from response"

    def test_is_flagged_false_by_default(self):
        """Test that is_flagged defaults to False for new stories."""
        story = StoryFactory(is_flagged=False)

        url = reverse("instagram:story_detail", kwargs={"story_id": story.story_id})
        response = self.client.get(url)

        assert response.status_code == status.HTTP_200_OK
        assert response.data["is_flagged"] is False

    def test_is_flagged_true_for_flagged_story(self):
        """Test that is_flagged is True for flagged stories."""
        story = StoryFactory(is_flagged=True)

        url = reverse("instagram:story_detail", kwargs={"story_id": story.story_id})
        response = self.client.get(url)

        assert response.status_code == status.HTTP_200_OK
        assert response.data["is_flagged"] is True

    def test_nested_user_detail_structure(self):
        """Test that nested user object contains detailed fields."""
        user = InstagramUserFactory(username="detailuser")
        story = StoryFactory(user=user)

        url = reverse("instagram:story_detail", kwargs={"story_id": story.story_id})
        response = self.client.get(url)

        assert response.status_code == status.HTTP_200_OK
        user_data = response.data["user"]

        expected_user_fields = [
            "uuid",
            "instagram_id",
            "username",
            "full_name",
            "profile_picture",
            "biography",
            "is_private",
            "is_verified",
            "media_count",
            "follower_count",
            "following_count",
            "allow_auto_update_stories",
            "allow_auto_update_profile",
            "auto_update_stories_limit_count",
            "auto_update_profile_limit_count",
            "created_at",
            "updated_at",
            "updated_at_from_api",
            "has_stories",
            "has_history",
        ]

        for field in expected_user_fields:
            assert field in user_data, f"Field '{field}' missing from user data"

    def test_user_has_stories_annotation(self):
        """Test that user's has_stories annotation is correct."""
        user = InstagramUserFactory(username="storyuser")
        story = StoryFactory(user=user)

        url = reverse("instagram:story_detail", kwargs={"story_id": story.story_id})
        response = self.client.get(url)

        assert response.status_code == status.HTTP_200_OK
        assert response.data["user"]["has_stories"] is True

    def test_user_has_history_annotation(self):
        """Test that user's has_history annotation is correct."""
        user = InstagramUserFactory(username="historyuser", full_name="Original Name")
        user.full_name = "Updated Name"
        user.save()

        story = StoryFactory(user=user)

        url = reverse("instagram:story_detail", kwargs={"story_id": story.story_id})
        response = self.client.get(url)

        assert response.status_code == status.HTTP_200_OK
        assert response.data["user"]["has_history"] is True

    def test_user_without_history(self):
        """Test that newly created user has has_history as True.

        django-simple-history creates initial record on creation.
        """
        user = InstagramUserFactory(username="nohistoryuser")
        story = StoryFactory(user=user)

        url = reverse("instagram:story_detail", kwargs={"story_id": story.story_id})
        response = self.client.get(url)

        assert response.status_code == status.HTTP_200_OK
        # has_history is True because django-simple-history creates a record on creation
        assert response.data["user"]["has_history"] is True

    def test_story_id_field_matches(self):
        """Test that story_id in response matches the requested story."""
        story = StoryFactory()

        url = reverse("instagram:story_detail", kwargs={"story_id": story.story_id})
        response = self.client.get(url)

        assert response.status_code == status.HTTP_200_OK
        assert response.data["story_id"] == story.story_id

    def test_user_uuid_field_matches(self):
        """Test that user UUID in response matches the story's user."""
        user = InstagramUserFactory()
        story = StoryFactory(user=user)

        url = reverse("instagram:story_detail", kwargs={"story_id": story.story_id})
        response = self.client.get(url)

        assert response.status_code == status.HTTP_200_OK
        assert response.data["user"]["uuid"] == str(user.uuid)

    def test_view_count_not_in_response(self):
        """Test that view_count is never exposed via the API."""
        story = StoryFactory()

        url = reverse("instagram:story_detail", kwargs={"story_id": story.story_id})
        response = self.client.get(url)

        assert response.status_code == status.HTTP_200_OK
        assert "view_count" not in response.data

    @patch("instagram.views.stories.increment_story_view_count.delay")
    def test_first_view_triggers_increment_task(self, mock_delay):
        story = StoryFactory()

        url = reverse("instagram:story_detail", kwargs={"story_id": story.story_id})
        self.client.get(url)

        mock_delay.assert_called_once_with(story.story_id)

    @patch("instagram.views.stories.increment_story_view_count.delay")
    def test_repeat_view_same_ip_does_not_trigger_again(self, mock_delay):
        story = StoryFactory()

        url = reverse("instagram:story_detail", kwargs={"story_id": story.story_id})
        self.client.get(url)
        self.client.get(url)

        mock_delay.assert_called_once_with(story.story_id)

    @patch("instagram.views.stories.increment_story_view_count.delay")
    def test_view_from_different_ip_triggers_again(self, mock_delay):
        story = StoryFactory()

        url = reverse("instagram:story_detail", kwargs={"story_id": story.story_id})
        self.client.get(url, REMOTE_ADDR="1.1.1.1")
        self.client.get(url, REMOTE_ADDR="2.2.2.2")

        expected_call_count = 2
        assert mock_delay.call_count == expected_call_count

    @patch("instagram.views.stories.increment_story_view_count.delay")
    def test_404_does_not_trigger_increment(self, mock_delay):
        url = reverse(
            "instagram:story_detail",
            kwargs={"story_id": "9999999999999999999"},
        )

        response = self.client.get(url)

        assert response.status_code == status.HTTP_404_NOT_FOUND
        mock_delay.assert_not_called()


class StorySimilarViewTest(TestCase):
    """Test suite for StorySimilarView endpoint."""

    def setUp(self):
        """Set up test client and common test data."""
        # Rolled-back TestCase inserts stay in the HNSW graph and hurt recall.
        if connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                cursor.execute("REINDEX INDEX story_emb_halfvec_hnsw_idx")
        self.client = APIClient()

    def test_similar_stories_success(self):
        """Test successful retrieval of similar stories ordered by similarity."""
        user = InstagramUserFactory()

        # Create source story with embedding
        source_story = StoryFactory(
            user=user,
            embedding=[0.1, 0.2, 0.3] * 512,
        )

        # Create similar stories with embeddings
        StoryFactory(
            user=user,
            embedding=[0.1, 0.2, 0.3] * 512,  # Very similar
        )
        StoryFactory(
            user=user,
            embedding=[0.5, 0.6, 0.7] * 512,  # Less similar
        )

        url = reverse(
            "instagram:story_similar",
            kwargs={"story_id": source_story.story_id},
        )
        response = self.client.get(url)

        assert response.status_code == status.HTTP_200_OK
        assert "results" in response.data
        assert len(response.data["results"]) == 2  # noqa: PLR2004

    def test_similar_stories_pagination(self):
        """Test pagination works correctly for similar stories."""
        user = InstagramUserFactory()

        # Create source story with embedding
        source_story = StoryFactory(
            user=user,
            embedding=[0.1, 0.2, 0.3] * 512,
        )

        # Create 25 similar stories with embeddings
        for _ in range(25):
            StoryFactory(user=user, embedding=[0.1, 0.2, 0.3] * 512)

        url = reverse(
            "instagram:story_similar",
            kwargs={"story_id": source_story.story_id},
        )
        response = self.client.get(url)

        assert response.status_code == status.HTTP_200_OK
        assert len(response.data["results"]) == 20  # noqa: PLR2004, Default page size
        assert response.data["next"] is not None
        assert "cursor=" in response.data["next"]
        assert "page=" not in response.data["next"]

    def test_similar_stories_custom_page_size(self):
        """Test custom page size parameter for similar stories."""
        user = InstagramUserFactory()

        # Create source story with embedding
        source_story = StoryFactory(
            user=user,
            embedding=[0.1, 0.2, 0.3] * 512,
        )

        # Create 15 similar stories with embeddings
        for _ in range(15):
            StoryFactory(user=user, embedding=[0.1, 0.2, 0.3] * 512)

        url = reverse(
            "instagram:story_similar",
            kwargs={"story_id": source_story.story_id},
        )
        response = self.client.get(url, {"page_size": 10})

        assert response.status_code == status.HTTP_200_OK
        assert len(response.data["results"]) == 10  # noqa: PLR2004

    def test_similar_stories_max_page_size(self):
        """Test that max page size (100) is enforced."""
        user = InstagramUserFactory()

        # Create source story with embedding
        source_story = StoryFactory(
            user=user,
            embedding=[0.1, 0.2, 0.3] * 512,
        )

        # Create 50 similar stories with embeddings
        for _ in range(50):
            StoryFactory(user=user, embedding=[0.1, 0.2, 0.3] * 512)

        url = reverse(
            "instagram:story_similar",
            kwargs={"story_id": source_story.story_id},
        )
        response = self.client.get(url, {"page_size": 200})  # Request more than max

        assert response.status_code == status.HTTP_200_OK
        assert len(response.data["results"]) == 50  # noqa: PLR2004, Not exceeding available

    def test_similar_stories_excludes_source_story(self):
        """Test that the source story is excluded from results."""
        user = InstagramUserFactory()

        # Create source story with embedding
        source_story = StoryFactory(
            user=user,
            embedding=[0.1, 0.2, 0.3] * 512,
        )

        # Create similar stories with embeddings
        StoryFactory(user=user, embedding=[0.1, 0.2, 0.3] * 512)

        url = reverse(
            "instagram:story_similar",
            kwargs={"story_id": source_story.story_id},
        )
        response = self.client.get(url)

        assert response.status_code == status.HTTP_200_OK
        results = response.data["results"]

        # Verify source story is not in results
        story_ids = [story["story_id"] for story in results]
        assert source_story.story_id not in story_ids

    def test_similar_stories_only_with_embeddings(self):
        """Test that only stories with embeddings are returned."""
        user = InstagramUserFactory()

        # Create source story with embedding
        source_story = StoryFactory(
            user=user,
            embedding=[0.1, 0.2, 0.3] * 512,
        )

        # Create stories with embeddings
        story_with_embedding = StoryFactory(user=user, embedding=[0.1, 0.2, 0.3] * 512)

        # Create stories without embeddings
        StoryFactory(user=user, embedding=None)
        StoryFactory(user=user, embedding=None)

        url = reverse(
            "instagram:story_similar",
            kwargs={"story_id": source_story.story_id},
        )
        response = self.client.get(url)

        assert response.status_code == status.HTTP_200_OK
        results = response.data["results"]

        # Only 1 story with embedding should be returned
        assert len(results) == 1
        assert results[0]["story_id"] == story_with_embedding.story_id

    def test_similar_stories_story_not_found(self):
        """Test error response when source story doesn't exist."""
        url = reverse(
            "instagram:story_similar",
            kwargs={"story_id": "9999999999999999999"},
        )
        response = self.client.get(url)

        assert response.status_code == status.HTTP_200_OK
        # Should return empty results
        assert len(response.data["results"]) == 0

    def test_similar_stories_no_embedding(self):
        """Test response when source story has no embedding."""
        user = InstagramUserFactory()

        # Create source story without embedding
        source_story = StoryFactory(user=user, embedding=None)

        # Create other stories with embeddings
        StoryFactory(user=user, embedding=[0.1, 0.2, 0.3] * 512)
        StoryFactory(user=user, embedding=[0.5, 0.6, 0.7] * 512)

        url = reverse(
            "instagram:story_similar",
            kwargs={"story_id": source_story.story_id},
        )
        response = self.client.get(url)

        assert response.status_code == status.HTTP_200_OK
        # Should return empty results
        assert len(response.data["results"]) == 0

    def test_similar_stories_no_other_stories_with_embeddings(self):
        """Test response when no other stories have embeddings."""
        user = InstagramUserFactory()

        # Create source story with embedding
        source_story = StoryFactory(user=user, embedding=[0.1, 0.2, 0.3] * 512)

        # Create other stories without embeddings
        StoryFactory(user=user, embedding=None)
        StoryFactory(user=user, embedding=None)

        url = reverse(
            "instagram:story_similar",
            kwargs={"story_id": source_story.story_id},
        )
        response = self.client.get(url)

        assert response.status_code == status.HTTP_200_OK
        # Should return empty results
        assert len(response.data["results"]) == 0

    def test_similar_stories_response_structure(self):
        """Test that response structure matches expected format."""
        user = InstagramUserFactory()

        # Create source story with embedding
        source_story = StoryFactory(user=user, embedding=[0.1, 0.2, 0.3] * 512)

        # Create similar stories
        StoryFactory(user=user, embedding=[0.1, 0.2, 0.3] * 512)

        url = reverse(
            "instagram:story_similar",
            kwargs={"story_id": source_story.story_id},
        )
        response = self.client.get(url)

        assert response.status_code == status.HTTP_200_OK
        assert "count" not in response.data
        assert "next" in response.data
        assert "previous" in response.data
        assert "results" in response.data

        # Verify story fields
        results = response.data["results"]
        assert len(results) > 0

        first_story = results[0]
        expected_fields = [
            "story_id",
            "user",
            "thumbnail",
            "blur_data_url",
            "media",
            "is_flagged",
            "created_at",
            "story_created_at",
        ]

        for field in expected_fields:
            assert field in first_story, f"Field '{field}' missing from response"

        # Verify user fields
        user_data = first_story["user"]
        expected_user_fields = [
            "uuid",
            "instagram_id",
            "username",
            "full_name",
            "profile_picture",
            "biography",
            "is_private",
            "is_verified",
            "media_count",
            "follower_count",
            "following_count",
            "allow_auto_update_stories",
            "allow_auto_update_profile",
            "created_at",
            "updated_at",
            "api_updated_at",
            "has_stories",
            "has_history",
        ]

        for field in expected_user_fields:
            assert field in user_data, f"Field '{field}' missing from user data"

    def test_similar_stories_unauthenticated_allowed(self):
        """Test unauthenticated access (IsAuthenticatedOrReadOnly)."""
        user = InstagramUserFactory()

        # Create source story with embedding
        source_story = StoryFactory(user=user, embedding=[0.1, 0.2, 0.3] * 512)

        # Create similar stories
        StoryFactory(user=user, embedding=[0.1, 0.2, 0.3] * 512)

        url = reverse(
            "instagram:story_similar",
            kwargs={"story_id": source_story.story_id},
        )
        response = self.client.get(url)

        assert response.status_code == status.HTTP_200_OK

    def test_similar_stories_page_navigation(self):
        """Test cursor navigation across similar story pages."""
        user = InstagramUserFactory()

        # Create source story with embedding
        source_story = StoryFactory(user=user, embedding=[0.1, 0.2, 0.3] * 512)

        # Create 25 similar stories
        for _ in range(25):
            StoryFactory(user=user, embedding=[0.1, 0.2, 0.3] * 512)

        url = reverse(
            "instagram:story_similar",
            kwargs={"story_id": source_story.story_id},
        )

        # Get first page
        response = self.client.get(url)
        assert response.status_code == status.HTTP_200_OK
        assert len(response.data["results"]) == 20  # noqa: PLR2004
        assert response.data["next"] is not None
        assert "cursor=" in response.data["next"]
        assert "page=" not in response.data["next"]
        assert response.data["previous"] is None

        # Follow next cursor to second page
        response2 = self.client.get(response.data["next"])
        assert response2.status_code == status.HTTP_200_OK
        assert len(response2.data["results"]) == 5  # noqa: PLR2004
        assert response2.data["next"] is None
        assert response2.data["previous"] is not None
        assert "cursor=" not in response2.data["previous"]

        # Follow previous link back to first page
        back = self.client.get(response2.data["previous"])
        assert back.status_code == status.HTTP_200_OK
        assert [s["story_id"] for s in back.data["results"]] == [
            s["story_id"] for s in response.data["results"]
        ]

    def test_similar_stories_from_multiple_users(self):
        """Test that similar stories from different users are returned."""
        user1 = InstagramUserFactory(username="user1")
        user2 = InstagramUserFactory(username="user2")

        # Create source story with embedding
        source_story = StoryFactory(user=user1, embedding=[0.1, 0.2, 0.3] * 512)

        # Create similar stories from different users
        StoryFactory(user=user1, embedding=[0.1, 0.2, 0.3] * 512)
        StoryFactory(user=user2, embedding=[0.1, 0.2, 0.3] * 512)

        url = reverse(
            "instagram:story_similar",
            kwargs={"story_id": source_story.story_id},
        )
        response = self.client.get(url)

        assert response.status_code == status.HTTP_200_OK
        results = response.data["results"]
        assert len(results) == 2  # noqa: PLR2004

        # Verify we have stories from both users
        usernames = {story["user"]["username"] for story in results}
        assert "user1" in usernames
        assert "user2" in usernames

    def test_story_model_defines_halfvec_hnsw_index(self):
        """Story.Meta.indexes includes the halfvec HNSW index."""
        indexes = Story._meta.indexes  # noqa: SLF001
        hnsw_indexes = [idx for idx in indexes if isinstance(idx, HnswIndex)]
        assert len(hnsw_indexes) == 1
        assert hnsw_indexes[0].name == "story_emb_halfvec_hnsw_idx"

    def test_similar_stories_runs_no_count_query(self):
        """SimilarCursorPagination avoids COUNT(*) scans."""
        user = InstagramUserFactory()
        source_story = StoryFactory(user=user, embedding=[0.1] * 1536)
        StoryFactory.create_batch(3, user=user, embedding=[0.2] * 1536)

        url = reverse(
            "instagram:story_similar",
            kwargs={"story_id": source_story.story_id},
        )
        with CaptureQueriesContext(connection) as ctx:
            response = self.client.get(url)

        assert response.status_code == status.HTTP_200_OK
        assert "count" not in response.data
        assert not any("COUNT(*)" in q["sql"] for q in ctx.captured_queries)
        assert any(
            "set_config('hnsw.iterative_scan', 'strict_order', true)" in q["sql"]
            for q in ctx.captured_queries
        )

    def test_similar_stories_pagination_edge_cases(self):
        """Invalid, out-of-range, and empty-result cursors return 404."""
        user = InstagramUserFactory()
        source_story = StoryFactory(user=user, embedding=[0.1] * 1536)
        for _ in range(25):
            StoryFactory(user=user, embedding=[0.2] * 1536)

        def _cursor(raw: str) -> str:
            return urlsafe_b64encode(raw.encode("ascii")).rstrip(b"=").decode("ascii")

        url = reverse(
            "instagram:story_similar",
            kwargs={"story_id": source_story.story_id},
        )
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
            "instagram:story_similar",
            kwargs={"story_id": "9999999999999999999"},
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
        back_to_page2 = self.client.get(page3.data["previous"])
        assert back_to_page2.status_code == status.HTTP_200_OK
        assert [s["story_id"] for s in back_to_page2.data["results"]] == [
            s["story_id"] for s in page2.data["results"]
        ]

    def test_similar_stories_max_results_cap(self):
        """Pagination caps total reachable results at max_results (200)."""
        user = InstagramUserFactory()
        source_story = StoryFactory(user=user, embedding=[0.1] * 1536)
        for i in range(205):
            StoryFactory(
                user=user,
                embedding=[float(i + 1) / 1000.0] + [0.0] * 1535,
            )

        url = reverse(
            "instagram:story_similar",
            kwargs={"story_id": source_story.story_id},
        )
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

    def test_similar_stories_over_40_distinct_embeddings(self):
        """Paging beyond ef_search=40 returns all distinct rows without duplicates."""
        user = InstagramUserFactory()
        source_story = StoryFactory(user=user, embedding=[0.0] * 1536)
        for i in range(1, 61):
            StoryFactory(
                user=user,
                embedding=[float(i) / 100.0] + [0.0] * 1535,
            )

        url = reverse(
            "instagram:story_similar",
            kwargs={"story_id": source_story.story_id},
        )
        seen_ids = []

        page_39 = self.client.get(url, {"page_size": 39})
        assert page_39.status_code == status.HTTP_200_OK
        assert len(page_39.data["results"]) == 39  # noqa: PLR2004
        assert page_39.data["next"] is not None

        next_url = f"{url}?page_size=20"
        for _ in range(3):
            resp = self.client.get(next_url)
            assert resp.status_code == status.HTTP_200_OK
            seen_ids.extend(item["story_id"] for item in resp.data["results"])
            next_url = resp.data["next"]

        assert next_url is None
        assert len(seen_ids) == 60  # noqa: PLR2004
        assert len(set(seen_ids)) == 60  # noqa: PLR2004

    def test_similar_stories_over_40_identical_embeddings(self):
        """Paging through >40 tied embeddings yields deterministic PK order."""
        user = InstagramUserFactory()
        source_story = StoryFactory(user=user, embedding=[0.0] * 1536)
        tied_ids = sorted(
            StoryFactory(user=user, embedding=[0.1] * 1536).story_id for _ in range(60)
        )
        for i in range(10):
            StoryFactory(
                user=user,
                embedding=[float(i + 5)] + [0.0] * 1535,
            )

        url = reverse(
            "instagram:story_similar",
            kwargs={"story_id": source_story.story_id},
        )

        seen_ids = []
        next_url = f"{url}?page_size=20"
        for _ in range(3):
            resp = self.client.get(next_url)
            assert resp.status_code == status.HTTP_200_OK
            seen_ids.extend(item["story_id"] for item in resp.data["results"])
            next_url = resp.data["next"]

        assert seen_ids == tied_ids

    def test_similar_stories_iterative_scan_guc_does_not_leak(self):
        """hnsw.iterative_scan is restored after deep paging inside an atomic test."""
        user = InstagramUserFactory()
        source_story = StoryFactory(user=user, embedding=[0.1] * 1536)
        for _ in range(45):
            StoryFactory(user=user, embedding=[0.2] * 1536)

        url = reverse(
            "instagram:story_similar",
            kwargs={"story_id": source_story.story_id},
        )
        with connection.cursor() as cursor:
            cursor.execute("SELECT set_config('hnsw.iterative_scan', 'off', true)")

        page1 = self.client.get(url, {"page_size": 25})
        assert page1.status_code == status.HTTP_200_OK
        with CaptureQueriesContext(connection) as ctx:
            response = self.client.get(page1.data["next"])
        assert response.status_code == status.HTTP_200_OK
        assert len(response.data["results"]) == 20  # noqa: PLR2004
        assert any(
            "set_config('hnsw.iterative_scan', 'strict_order', true)" in q["sql"]
            for q in ctx.captured_queries
        )

        with connection.cursor() as cursor:
            cursor.execute("SHOW hnsw.iterative_scan")
            assert cursor.fetchone()[0] == "off"

    def test_similar_cursor_pagination_openapi_schema(self):
        """OpenAPI schema exposes cursor and page_size without a count field."""
        paginator = SimilarCursorPagination()
        params = paginator.get_schema_operation_parameters(None)
        param_names = [p["name"] for p in params]
        assert param_names == ["cursor", "page_size"]

        schema = paginator.get_paginated_response_schema(
            {"type": "array", "items": {}},
        )
        assert "count" not in schema["properties"]
        assert set(schema["properties"].keys()) == {"next", "previous", "results"}

    def test_similar_stories_uses_hnsw_index_explain(self):
        """The similarity queryset can use story_emb_halfvec_hnsw_idx."""
        qs = (
            Story.objects.filter(embedding__isnull=False)
            .exclude(story_id="missing")
            .order_by(
                L2Distance(
                    Cast("embedding", HalfVectorField(dimensions=1536)),
                    [0.1] * 1536,
                ),
                "story_id",
            )[:21]
        )
        sql, params = qs.query.sql_with_params()
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("SET LOCAL enable_seqscan = off")
            cursor.execute(f"EXPLAIN {sql}", params)
            plan = "\n".join(row[0] for row in cursor.fetchall())

        assert "story_emb_halfvec_hnsw_idx" in plan


def _select_lists(queries, table):
    """Return the SELECT list (text before the first FROM) of queries on a table."""
    return [
        q["sql"].split(" FROM ")[0]
        for q in queries
        if q["sql"].startswith("SELECT") and f' FROM "{table}"' in q["sql"]
    ]


class StoryQueryColumnsTest(TestCase):
    """Story endpoints should not load columns their serializers never read."""

    def setUp(self):
        # Rolled-back TestCase inserts stay in the HNSW graph and hurt recall.
        if connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                cursor.execute("REINDEX INDEX story_emb_halfvec_hnsw_idx")
        cache.clear()
        self.client = APIClient()
        self.story = StoryFactory(
            embedding=[0.1] * 1536,
            raw_api_data={"a": 1},
            moderation_result={"flagged": False},
        )
        StoryFactory(user=self.story.user, embedding=[0.2] * 1536)

    def _get(self, url):
        with CaptureQueriesContext(connection) as ctx:
            response = self.client.get(url)
        assert response.status_code == status.HTTP_200_OK
        return ctx.captured_queries

    def _assert_columns(self, story_selects, user_selects):
        assert story_selects
        assert user_selects
        for sql in story_selects:
            for column in ("embedding", "raw_api_data", "moderation_result"):
                assert f'"{column}"' not in sql
        for sql in user_selects:
            assert '"raw_api_data"' not in sql
            assert '"view_count"' not in sql

    def test_list(self):
        queries = self._get(reverse("instagram:story_list"))
        self._assert_columns(
            _select_lists(queries, "instagram_story"),
            _select_lists(queries, "instagram_user"),
        )

    def test_detail(self):
        url = reverse(
            "instagram:story_detail",
            kwargs={"story_id": self.story.story_id},
        )
        queries = self._get(url)
        self._assert_columns(
            _select_lists(queries, "instagram_story"),
            _select_lists(queries, "instagram_user"),
        )

    def test_similar(self):
        url = reverse(
            "instagram:story_similar",
            kwargs={"story_id": self.story.story_id},
        )
        queries = self._get(url)
        # The page query is the one ordered by L2 distance. The lookup of the
        # source story's embedding selects that column on purpose.
        page_queries = [q for q in queries if "<->" in q["sql"]]
        self._assert_columns(
            _select_lists(page_queries, "instagram_story"),
            _select_lists(queries, "instagram_user"),
        )


class SimilarCursorPaginationTransactionTest(TransactionTestCase):
    """Transaction-level checks for SimilarCursorPagination GUC handling."""

    def _similarity_queryset(self):
        return Story.objects.filter(embedding__isnull=False).order_by(
            L2Distance(
                Cast("embedding", HalfVectorField(dimensions=1536)),
                [0.1] * 1536,
            ),
            "story_id",
        )

    def test_unset_guc_on_fresh_connection_restores_default(self):
        """When pgvector was not loaded before an atomic block, restore reset_val."""
        connection.close()
        qs = self._similarity_queryset()

        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("SELECT current_setting('hnsw.iterative_scan', true)")
                assert cursor.fetchone()[0] is None

            SimilarCursorPagination()._fetch_postgres_slice(qs, 0, 1)  # noqa: SLF001

            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT setting, reset_val FROM pg_settings "
                    "WHERE name = 'hnsw.iterative_scan'",
                )
                setting, reset_val = cursor.fetchone()
                assert setting == reset_val

    def test_autocommit_does_not_leak_iterative_scan(self):
        """Autocommit requests keep strict_order scoped to the internal atomic block."""
        assert not connection.in_atomic_block
        assert connection.get_autocommit()
        qs = self._similarity_queryset()

        try:
            with connection.cursor() as cursor:
                cursor.execute("SET hnsw.iterative_scan = 'off'")

            SimilarCursorPagination()._fetch_postgres_slice(qs, 0, 1)  # noqa: SLF001

            with connection.cursor() as cursor:
                cursor.execute("SHOW hnsw.iterative_scan")
                assert cursor.fetchone()[0] == "off"
        finally:
            with connection.cursor() as cursor:
                cursor.execute("RESET hnsw.iterative_scan")


class StoryViewCountOrderingTest(TestCase):
    """Tests for view_count ordering on StoryListView."""

    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.url = reverse("instagram:story_list")

    def _decode_raw_cursor(self, url: str) -> str:
        cursor = parse.parse_qs(parse.urlparse(url).query)["cursor"][0]
        padded = cursor + ("=" * (-len(cursor) % 4))
        return b64decode(padded.encode("ascii"), altchars=b"-_").decode("ascii")

    def _set_created_at(self, story: Story, value):
        Story.objects.filter(pk=story.pk).update(created_at=value)
        story.refresh_from_db(fields=["created_at"])

    def test_ordering_desc_and_asc_with_tiebreakers(self):
        """Primary view_count ordering uses created_at then pk as tie-breakers."""
        now = timezone.now()
        older = StoryFactory(story_id="aaa", view_count=5)
        newer_low = StoryFactory(story_id="bbb", view_count=5)
        newer_high = StoryFactory(story_id="ccc", view_count=5)
        top = StoryFactory(story_id="ddd", view_count=42)
        zero = StoryFactory(story_id="eee", view_count=0)

        self._set_created_at(older, now - timedelta(days=1))
        self._set_created_at(newer_low, now)
        self._set_created_at(newer_high, now)
        self._set_created_at(top, now - timedelta(days=5))
        self._set_created_at(zero, now)

        resp_desc = self.client.get(self.url, {"ordering": "-view_count"})
        assert resp_desc.status_code == status.HTTP_200_OK
        assert [s["story_id"] for s in resp_desc.data["results"]] == [
            top.story_id,
            newer_high.story_id,
            newer_low.story_id,
            older.story_id,
            zero.story_id,
        ]
        assert all("view_count" not in s for s in resp_desc.data["results"])

        cache.clear()
        resp_asc = self.client.get(self.url, {"ordering": "view_count"})
        assert resp_asc.status_code == status.HTTP_200_OK
        assert [s["story_id"] for s in resp_asc.data["results"]] == [
            zero.story_id,
            older.story_id,
            newer_low.story_id,
            newer_high.story_id,
            top.story_id,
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
        older = StoryFactory(view_count=0)
        newer = StoryFactory(view_count=0)
        self._set_created_at(older, now - timedelta(hours=2))
        self._set_created_at(newer, now)

        resp = self.client.get(self.url, {"ordering": "-view_count"})
        assert [s["story_id"] for s in resp.data["results"]] == [
            newer.story_id,
            older.story_id,
        ]

    def test_invalid_and_compound_ordering_edge_cases(self):
        """Handles whitespace, invalid tokens, duplicates, and secondary view_count."""
        s_low = StoryFactory(view_count=1)
        s_high = StoryFactory(view_count=9)

        for raw_ordering in (
            " -view_count ",
            "-view_count,invalid",
            "-view_count,created_at",
        ):
            cache.clear()
            resp = self.client.get(self.url, {"ordering": raw_ordering})
            assert resp.status_code == status.HTTP_200_OK
            assert [s["story_id"] for s in resp.data["results"]] == [
                s_high.story_id,
                s_low.story_id,
            ]

        # Secondary view_count keeps standard keyset cursor mode.
        cache.clear()
        resp_secondary = self.client.get(
            self.url,
            {"ordering": "-created_at,-view_count", "page_size": 1},
        )
        assert resp_secondary.status_code == status.HTTP_200_OK
        raw_cursor = self._decode_raw_cursor(resp_secondary.data["next"])
        assert not raw_cursor.startswith("vo=")

    def test_pagination_navigation_cap_and_empty_page_after_delete(self):
        """Traverses opaque vo= cursors, enforces cap, and returns 200 after delete."""
        stories = [StoryFactory(view_count=i) for i in range(5)]
        expected_ids = [s.story_id for s in reversed(stories)]

        page1 = self.client.get(self.url, {"ordering": "-view_count", "page_size": 2})
        assert page1.status_code == status.HTTP_200_OK
        assert page1.data["previous"] is None
        assert [s["story_id"] for s in page1.data["results"]] == expected_ids[:2]
        assert self._decode_raw_cursor(page1.data["next"]) == "vo=2"

        page2 = self.client.get(page1.data["next"])
        assert page2.status_code == status.HTTP_200_OK
        assert [s["story_id"] for s in page2.data["results"]] == expected_ids[2:4]
        assert "cursor=" not in page2.data["previous"]

        page3 = self.client.get(page2.data["next"])
        assert page3.status_code == status.HTTP_200_OK
        assert [s["story_id"] for s in page3.data["results"]] == expected_ids[4:]
        assert page3.data["next"] is None
        assert self._decode_raw_cursor(page3.data["previous"]) == "vo=2"

        # Deleting remaining rows before following a valid next link yields 200 empty.
        cache.clear()
        next_url = page2.data["next"]
        Story.objects.filter(story_id=expected_ids[4]).delete()
        deleted_resp = self.client.get(next_url)
        assert deleted_resp.status_code == status.HTTP_200_OK
        assert deleted_resp.data["results"] == []
        assert deleted_resp.data["next"] is None
        assert deleted_resp.data["previous"] is not None

        cap = StoryCursorPagination.view_count_max_results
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
        StoryFactory.create_batch(3)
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
        """Combines view_count ordering with user and search filters."""
        user = InstagramUserFactory(username="popularstoryuser")
        other = InstagramUserFactory(username="otherstoryuser")
        StoryFactory(user=other, view_count=99)
        low = StoryFactory(user=user, view_count=2)
        high = StoryFactory(user=user, view_count=8)

        resp = self.client.get(
            self.url,
            {
                "ordering": "-view_count",
                "user": str(user.uuid),
                "search": "popularstoryuser",
            },
        )
        assert resp.status_code == status.HTTP_200_OK
        assert [s["story_id"] for s in resp.data["results"]] == [
            high.story_id,
            low.story_id,
        ]

    def test_query_omits_view_count_from_select_and_avoids_n_plus_one(self):
        """Story list keeps view_count out of SELECT and skips heavy columns."""
        user = InstagramUserFactory(raw_api_data={"big": "data"})
        StoryFactory(
            user=user,
            view_count=12,
            raw_api_data={"a": 1},
            moderation_result={"flagged": False},
            embedding=[0.1] * 1536,
        )
        StoryFactory(user=user, view_count=4)

        with CaptureQueriesContext(connection) as ctx:
            resp = self.client.get(self.url, {"ordering": "-view_count"})

        assert resp.status_code == status.HTTP_200_OK
        expected_queries = 2
        assert len(ctx.captured_queries) == expected_queries
        for query in ctx.captured_queries:
            select_clause = query["sql"].split(" FROM ", 1)[0]
            assert '"view_count"' not in select_clause
            for col in ('"embedding"', '"raw_api_data"', '"moderation_result"'):
                assert col not in query["sql"]

    def test_canonical_cache_key_and_dynamic_ttl(self):
        """Ignores unknown params and caches view_count sorting for 300s vs 30s."""
        StoryFactory(view_count=3)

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
        """GET /schema/ documents ordering param on /instagram/stories/."""
        schema_resp = self.client.get(reverse("api-schema"), {"format": "json"})
        assert schema_resp.status_code == status.HTTP_200_OK
        schema = schema_resp.json()
        params = schema["paths"]["/instagram/stories/"]["get"]["parameters"]
        ordering_param = next(p for p in params if p["name"] == "ordering")
        assert "view_count" in ordering_param["description"]

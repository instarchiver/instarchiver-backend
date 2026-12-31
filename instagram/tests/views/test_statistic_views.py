import json
from datetime import timedelta

from django.core.cache import cache
from django.db import connection
from django.test import TestCase
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from instagram.models import Story
from instagram.tests.factories import InstagramUserFactory
from instagram.tests.factories import PostFactory
from instagram.tests.factories import PostMediaFactory
from instagram.tests.factories import StoryFactory
from instagram.views.statistic import POPULAR_LIMIT

EMPTY_QUERY_COUNT = 3
COLD_QUERY_COUNT = 6
TOTAL_ITEMS = 23


class InstagramStatisticViewTest(TestCase):
    """Tests for the archive statistics and popular content endpoint."""

    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.url = reverse("instagram:statistic")

    def tearDown(self):
        cache.clear()

    def test_empty_database_returns_zeros_and_empty_lists(self):
        with CaptureQueriesContext(connection) as ctx:
            response = self.client.get(self.url)

        assert response.status_code == status.HTTP_200_OK
        assert response.data == {
            "total_users": 0,
            "total_stories": 0,
            "total_posts": 0,
            "popular_stories": [],
            "popular_posts": [],
        }
        assert len(ctx.captured_queries) == EMPTY_QUERY_COUNT
        for query in ctx.captured_queries:
            assert "COUNT(" in query["sql"]

    def test_popular_stories_ordered_by_view_count_with_tiebreakers_and_limit(self):
        user = InstagramUserFactory()
        now = timezone.now()
        earlier = now - timedelta(hours=2)
        oldest = now - timedelta(hours=4)

        stories = []
        top_flagged = StoryFactory(
            story_id="9999999999999999999",
            user=user,
            view_count=500,
            is_flagged=True,
            thumbnail="stories/top.jpg",
            media="stories/top.mp4",
        )
        Story.objects.filter(pk=top_flagged.pk).update(created_at=oldest)
        stories.append(top_flagged)

        tie_specs = [
            ("1000000000000000001", earlier),
            ("1000000000000000002", earlier),
            ("1000000000000000000", now),
        ]
        for story_id, created_at in tie_specs:
            story = StoryFactory(
                story_id=story_id,
                user=user,
                view_count=400,
                thumbnail=f"stories/{story_id}.jpg",
                media=f"stories/{story_id}.mp4",
            )
            Story.objects.filter(pk=story.pk).update(created_at=created_at)
            stories.append(story)

        for index in range(19):
            story = StoryFactory(
                story_id=f"20000000000000000{index:02d}",
                user=user,
                view_count=300 - index,
                thumbnail=f"stories/s{index}.jpg",
                media=f"stories/s{index}.mp4",
            )
            Story.objects.filter(pk=story.pk).update(
                created_at=oldest - timedelta(minutes=index),
            )
            stories.append(story)

        expected_ids = [
            "9999999999999999999",
            "1000000000000000000",
            "1000000000000000002",
            "1000000000000000001",
            *[f"20000000000000000{index:02d}" for index in range(16)],
        ]

        response = self.client.get(self.url)

        assert response.status_code == status.HTTP_200_OK
        assert response.data["total_stories"] == len(stories)
        popular = response.data["popular_stories"]
        assert len(popular) == POPULAR_LIMIT
        assert [item["story_id"] for item in popular] == expected_ids
        assert popular[0]["is_flagged"] is True
        assert all("view_count" not in item for item in popular)

    def test_popular_posts_ordered_by_view_count_with_tiebreakers_and_limit(self):
        user = InstagramUserFactory(username="popular_author")
        now = timezone.now()
        earlier = now - timedelta(hours=2)

        top_post = PostFactory(
            id="post_top",
            user=user,
            view_count=500,
            post_created_at=earlier,
            thumbnail="posts/post_top.jpg",
        )
        PostMediaFactory(post=top_post, media="posts/post_top.mp4")

        tie_specs = [
            ("post_tie_a", earlier),
            ("post_tie_b", earlier),
            ("post_tie_newer", now),
        ]
        for post_id, post_created_at in tie_specs:
            post = PostFactory(
                id=post_id,
                user=user,
                view_count=400,
                post_created_at=post_created_at,
                thumbnail=f"posts/{post_id}.jpg",
            )
            PostMediaFactory(post=post, media=f"posts/{post_id}.mp4")

        for index in range(19):
            post_id = f"post_{index:02d}"
            post = PostFactory(
                id=post_id,
                user=user,
                view_count=300 - index,
                post_created_at=earlier - timedelta(minutes=index),
                thumbnail=f"posts/{post_id}.jpg",
            )
            PostMediaFactory(post=post, media=f"posts/{post_id}.mp4")

        expected_ids = [
            "post_top",
            "post_tie_newer",
            "post_tie_b",
            "post_tie_a",
            *[f"post_{index:02d}" for index in range(16)],
        ]

        response = self.client.get(self.url)

        assert response.status_code == status.HTTP_200_OK
        assert response.data["total_posts"] == TOTAL_ITEMS
        popular = response.data["popular_posts"]
        assert len(popular) == POPULAR_LIMIT
        assert [item["id"] for item in popular] == expected_ids
        for item in popular:
            assert "view_count" not in item
            assert item["user"] == {"username": "popular_author"}
            assert len(item["media"]) == 1
            assert item["media"][0]["media"]

    def test_query_count_lean_select_and_cache_hit_with_invalid_auth_header(self):
        user = InstagramUserFactory(raw_api_data={"big": "user"})
        StoryFactory(
            user=user,
            thumbnail="stories/lean.jpg",
            media="stories/lean.mp4",
            raw_api_data={"big": "story"},
            moderation_result={"flagged": False},
            embedding=[0.1] * 1536,
        )
        post = PostFactory(
            user=user,
            thumbnail="posts/lean.jpg",
            raw_data={"big": "post"},
            moderation_result={"flagged": False},
            embedding=[0.2] * 1536,
        )
        PostMediaFactory(post=post, media="posts/lean.mp4")

        with CaptureQueriesContext(connection) as miss_ctx:
            first_response = self.client.get(self.url)

        assert first_response.status_code == status.HTTP_200_OK
        assert len(miss_ctx.captured_queries) == COLD_QUERY_COUNT
        for query in miss_ctx.captured_queries:
            sql = query["sql"]
            select_clause = sql.split(" FROM ", 1)[0]
            assert "view_count" not in select_clause
            for col in (
                '"embedding"',
                '"raw_data"',
                '"raw_api_data"',
                '"moderation_result"',
            ):
                assert col not in sql

        with CaptureQueriesContext(connection) as hit_ctx:
            second_response = self.client.get(
                f"{self.url}?_=1",
                headers={"authorization": "Bearer invalid-token"},
            )

        assert second_response.status_code == status.HTTP_200_OK
        assert len(hit_ctx.captured_queries) == 0
        assert second_response.data == first_response.data

    def test_cache_key_ignores_host_for_absolute_storage_and_scopes_for_relative_storage(  # noqa: E501
        self,
    ):
        user = InstagramUserFactory()
        StoryFactory(
            user=user,
            thumbnail="stories/cache.jpg",
            media="stories/cache.mp4",
        )
        post = PostFactory(user=user, thumbnail="posts/cache.jpg")
        PostMediaFactory(post=post, media="posts/cache.mp4")

        with override_settings(ALLOWED_HOSTS=["testserver", "other.example"]):
            first_abs = self.client.get(self.url, headers={"host": "testserver"})
            assert first_abs.status_code == status.HTTP_200_OK
            with CaptureQueriesContext(connection) as abs_hit_ctx:
                second_abs = self.client.get(
                    self.url,
                    headers={"host": "other.example"},
                )

            assert second_abs.status_code == status.HTTP_200_OK
            assert len(abs_hit_ctx.captured_queries) == 0
            assert second_abs.data == first_abs.data

        cache.clear()

        with override_settings(
            ALLOWED_HOSTS=["testserver", "other.example"],
            MEDIA_URL="/media/",
        ):
            first_rel = self.client.get(self.url, headers={"host": "testserver"})
            assert first_rel.status_code == status.HTTP_200_OK
            with CaptureQueriesContext(connection) as rel_miss_ctx:
                second_rel = self.client.get(
                    self.url,
                    headers={"host": "other.example"},
                )

            assert second_rel.status_code == status.HTTP_200_OK
            assert len(rel_miss_ctx.captured_queries) == COLD_QUERY_COUNT
            assert first_rel.data["popular_stories"][0]["thumbnail"].startswith(
                "http://testserver/media/",
            )
            assert second_rel.data["popular_stories"][0]["thumbnail"].startswith(
                "http://other.example/media/",
            )
            assert first_rel.data["popular_posts"][0]["thumbnail"].startswith(
                "http://testserver/media/",
            )
            assert second_rel.data["popular_posts"][0]["thumbnail"].startswith(
                "http://other.example/media/",
            )

    def test_openapi_schema_documents_statistic_popular_fields(self):
        response = self.client.get(reverse("api-schema"), {"format": "json"})

        assert response.status_code == status.HTTP_200_OK
        schema = json.loads(response.content)
        operation = schema["paths"]["/instagram/statistic/"]["get"]
        assert "security" not in operation or operation["security"] == [{}]

        response_schema = operation["responses"]["200"]["content"]["application/json"][
            "schema"
        ]
        if "$ref" in response_schema:
            schema_name = response_schema["$ref"].rsplit("/", 1)[-1]
            response_schema = schema["components"]["schemas"][schema_name]

        properties = response_schema["properties"]
        assert {
            "total_users",
            "total_stories",
            "total_posts",
            "popular_stories",
            "popular_posts",
        } <= set(properties.keys())

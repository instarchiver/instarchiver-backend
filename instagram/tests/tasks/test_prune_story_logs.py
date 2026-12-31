from datetime import timedelta

import pytest
from django.core.cache import cache
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from instagram.models.story import UserUpdateStoryLog
from instagram.tasks.story import prune_old_user_update_story_logs
from instagram.tests.factories import InstagramUserFactory


class PruneOldUserUpdateStoryLogsTest(TestCase):
    """Tests for prune_old_user_update_story_logs and its created_at index."""

    def setUp(self):
        cache.clear()
        self.user = InstagramUserFactory()

    def _create_log(self, *, days_old: int) -> UserUpdateStoryLog:
        log = UserUpdateStoryLog.objects.create(
            user=self.user,
            status=UserUpdateStoryLog.STATUS_COMPLETED,
            message="ok",
        )
        if days_old:
            UserUpdateStoryLog.objects.filter(pk=log.pk).update(
                created_at=timezone.now() - timedelta(days=days_old),
            )
        return log

    def test_model_defines_created_at_index(self):
        indexes = UserUpdateStoryLog._meta.indexes  # noqa: SLF001
        index_names = [idx.name for idx in indexes]
        assert "story_update_log_created_idx" in index_names

    def test_prunes_old_logs_without_order_by_and_keeps_recent(self):
        for _ in range(5):
            self._create_log(days_old=35)
        recent = self._create_log(days_old=0)

        with CaptureQueriesContext(connection) as ctx:
            result = prune_old_user_update_story_logs(
                days=30,
                batch_size=2,
                max_batches=10,
            )

        assert result == {"deleted": 5, "batches": 3, "has_more": False}
        assert list(UserUpdateStoryLog.objects.values_list("pk", flat=True)) == [
            recent.pk,
        ]
        select_sqls = [
            q["sql"] for q in ctx.captured_queries if q["sql"].startswith("SELECT")
        ]
        assert select_sqls
        assert all("ORDER BY" not in sql for sql in select_sqls)

    def test_skips_when_lock_is_held(self):
        self._create_log(days_old=35)
        cache.set("lock:prune_old_user_update_story_logs", 1, timeout=60)

        result = prune_old_user_update_story_logs(days=30, batch_size=10, max_batches=5)

        assert result == {"skipped": True, "deleted": 0}
        assert UserUpdateStoryLog.objects.count() == 1

    def test_rejects_non_positive_arguments(self):
        with pytest.raises(ValueError, match="must be >= 1"):
            prune_old_user_update_story_logs(days=0)

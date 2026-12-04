from datetime import timedelta

import pytest
from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone

from api_logs.models import APIRequestLog
from api_logs.tasks import prune_old_api_request_logs
from api_logs.tests.factories import APIRequestLogFactory


class PruneOldAPIRequestLogsTest(TestCase):
    """Tests for prune_old_api_request_logs."""

    def setUp(self):
        cache.clear()

    def test_prunes_old_logs_in_batches_and_keeps_recent(self):
        old_logs = APIRequestLogFactory.create_batch(5)
        recent_log = APIRequestLogFactory()

        old_time = timezone.now() - timedelta(days=35)
        APIRequestLog.objects.filter(pk__in=[row.pk for row in old_logs]).update(
            created_at=old_time,
        )

        result = prune_old_api_request_logs(days=30, batch_size=2, max_batches=10)

        assert result == {"deleted": 5, "batches": 3, "has_more": False}
        assert list(APIRequestLog.objects.values_list("pk", flat=True)) == [
            recent_log.pk,
        ]

    def test_respects_max_batches_and_reports_has_more(self):
        old_logs = APIRequestLogFactory.create_batch(5)
        old_time = timezone.now() - timedelta(days=35)
        APIRequestLog.objects.filter(pk__in=[row.pk for row in old_logs]).update(
            created_at=old_time,
        )

        result = prune_old_api_request_logs(days=30, batch_size=2, max_batches=2)

        assert result == {"deleted": 4, "batches": 2, "has_more": True}
        assert APIRequestLog.objects.count() == 1

    def test_empty_table_returns_zero(self):
        result = prune_old_api_request_logs(days=30, batch_size=10, max_batches=5)

        assert result == {"deleted": 0, "batches": 0, "has_more": False}

    def test_rejects_non_positive_arguments(self):
        for kwargs in (
            {"days": 0},
            {"days": -1},
            {"batch_size": 0},
            {"max_batches": 0},
        ):
            with pytest.raises(ValueError, match="must be >= 1"):
                prune_old_api_request_logs(**kwargs)

    def test_skips_when_lock_is_held(self):
        old_log = APIRequestLogFactory()
        APIRequestLog.objects.filter(pk=old_log.pk).update(
            created_at=timezone.now() - timedelta(days=35),
        )
        cache.set("lock:prune_old_api_request_logs", 1, timeout=60)

        result = prune_old_api_request_logs(days=30, batch_size=10, max_batches=5)

        assert result == {"skipped": True, "deleted": 0}
        assert APIRequestLog.objects.count() == 1

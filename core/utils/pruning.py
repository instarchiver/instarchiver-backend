from datetime import timedelta
from typing import Any

from django.core.cache import cache
from django.utils import timezone

DEFAULT_LOCK_TIMEOUT_SECONDS = 600


def prune_old_rows(
    model: Any,
    *,
    lock_key: str,
    days: int = 30,
    batch_size: int = 5000,
    max_batches: int = 20,
) -> dict[str, int | bool]:
    """Delete rows older than days in bounded batches under a cache lock.

    Args:
        model: Django model class with a created_at DateTimeField.
        lock_key: Cache key used to prevent overlapping prune runs.
        days: Minimum age in days for rows to be deleted (>= 1).
        batch_size: Maximum rows deleted per query (>= 1).
        max_batches: Maximum delete batches per invocation (>= 1).

    Returns:
        Summary dictionary with deleted count, batches run, and has_more or skipped.

    Raises:
        ValueError: If days, batch_size, or max_batches is less than 1.
    """
    if days < 1 or batch_size < 1 or max_batches < 1:
        msg = "days, batch_size, and max_batches must be >= 1"
        raise ValueError(msg)

    if not cache.add(lock_key, 1, timeout=DEFAULT_LOCK_TIMEOUT_SECONDS):
        return {"skipped": True, "deleted": 0}

    try:
        cutoff = timezone.now() - timedelta(days=days)
        total_deleted = 0
        batches = 0
        has_more = False
        for _ in range(max_batches):
            pks = list(
                model.objects.filter(created_at__lt=cutoff)
                .order_by()
                .values_list("pk", flat=True)[:batch_size],
            )
            if not pks:
                break
            deleted, _ = model.objects.filter(pk__in=pks).delete()
            total_deleted += deleted
            batches += 1
            if len(pks) < batch_size:
                break
        else:
            has_more = model.objects.filter(created_at__lt=cutoff).exists()

        return {
            "deleted": total_deleted,
            "batches": batches,
            "has_more": has_more,
        }
    finally:
        cache.delete(lock_key)

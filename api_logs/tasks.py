import logging

from celery import shared_task

from api_logs.models import APIRequestLog
from core.utils.pruning import prune_old_rows

logger = logging.getLogger(__name__)


@shared_task(ignore_result=True)
def prune_old_api_request_logs(
    days: int = 30,
    batch_size: int = 5000,
    max_batches: int = 20,
) -> dict[str, int | bool]:
    """Delete APIRequestLog rows older than days in bounded batches.

    Run periodically by Celery Beat.
    """
    result = prune_old_rows(
        APIRequestLog,
        lock_key="lock:prune_old_api_request_logs",
        days=days,
        batch_size=batch_size,
        max_batches=max_batches,
    )
    logger.info("Pruned APIRequestLog: %s", result)
    return result

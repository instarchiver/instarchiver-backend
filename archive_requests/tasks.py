import logging
from functools import partial

from celery import shared_task
from celery.exceptions import Retry
from django.db import transaction
from django.utils import timezone

from archive_requests.models import PostArchiveRequest
from archive_requests.models import StoryArchiveRequest
from core.utils.saveapi import is_retryable_error
from instagram.tasks.post import queue_post_pipeline

logger = logging.getLogger(__name__)


@shared_task(bind=True, max_retries=3)
def process_post_archive_request(self, request_id, data):
    """Archive the post of a queued POST /instagram/posts/ request.

    Only a pending row is claimed, so a duplicate message or a finished row is
    skipped. Every error that isn't retried leaves the row failed.

    Args:
        request_id (int): primary key of the PostArchiveRequest
        data (dict): CreatePostSerializer validated_data, with url or raw

    Returns:
        dict: operation result with success status and details
    """
    archive_request = _claim(PostArchiveRequest, request_id)
    if archive_request is None:
        return {"success": False, "skipped": True, "request_id": request_id}

    try:
        archive_request.process(data)
    except Exception as exc:  # noqa: BLE001
        return _handle_failure(self, archive_request, data, exc)

    if archive_request.created:
        # robust: a broker error is logged and the periodic tasks catch up later.
        transaction.on_commit(
            partial(queue_post_pipeline, archive_request.post_id),
            robust=True,
        )

    return {
        "success": True,
        "request_id": request_id,
        "post_id": archive_request.post_id,
        "created": archive_request.created,
    }


@shared_task
def process_story_archive_request(request_id, data):
    """Archive the story of a queued POST /instagram/stories/ request.

    Only a pending row is claimed, so a duplicate message or a finished row is
    skipped. Nothing here calls an outside API, so errors aren't retried; the
    row is marked failed and the client can send the story again.

    Args:
        request_id (int): primary key of the StoryArchiveRequest
        data (dict): CreateStorySerializer validated_data

    Returns:
        dict: operation result with success status and details
    """
    archive_request = _claim(StoryArchiveRequest, request_id)
    if archive_request is None:
        return {"success": False, "skipped": True, "request_id": request_id}

    try:
        archive_request.process(data)
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "Story archive request %s failed: %s",
            request_id,
            exc,
            exc_info=exc,
        )
        archive_request.mark_failed(exc)
        return {
            "success": False,
            "request_id": request_id,
            "error_code": archive_request.error_code,
        }

    return {
        "success": True,
        "request_id": request_id,
        "story_id": archive_request.story_id,
        "created": archive_request.created,
    }


def _claim(model, request_id):
    """Move a pending archive request to processing and return it.

    Args:
        model (type[ArchiveRequest]): PostArchiveRequest or StoryArchiveRequest
        request_id (int): primary key of the row

    Returns:
        ArchiveRequest or None: the claimed row, or None if it wasn't pending
    """
    claimed = model.objects.filter(
        pk=request_id,
        status=model.STATUS_PENDING,
    ).update(
        status=model.STATUS_PROCESSING,
        # update() skips auto_now.
        updated_at=timezone.now(),
    )
    if not claimed:
        logger.info("%s %s is not pending, skipping", model.__name__, request_id)
        return None
    return model.objects.get(pk=request_id)


def _handle_failure(task, archive_request, data, exc):
    """Requeue, retry or fail an archive request after an error.

    Eager mode never requeues or retries, because both would run inline.

    Args:
        task (celery.Task): the bound process_post_archive_request task
        archive_request (PostArchiveRequest): the claimed row
        data (dict): task data to send again
        exc (Exception): the error from processing

    Returns:
        dict: operation result for the failed or requeued run
    """
    request_id = archive_request.pk
    if not task.request.is_eager:
        try:
            if getattr(exc, "is_rate_limited", False) and exc.retry_after:
                archive_request.set_status(PostArchiveRequest.STATUS_PENDING)
                task.apply_async(args=[request_id, data], countdown=exc.retry_after)
                logger.warning(
                    "Rate limited on post archive request %s, requeued in %ss",
                    request_id,
                    exc.retry_after,
                )
                return {"success": False, "rescheduled": True, "request_id": request_id}

            if is_retryable_error(exc) and task.request.retries < task.max_retries:
                archive_request.set_status(PostArchiveRequest.STATUS_PENDING)
                countdown = 60 * (2**task.request.retries)
                raise task.retry(exc=exc, countdown=countdown) from exc  # noqa: TRY301
        except Retry:
            raise
        except Exception:
            # The broker is down, so the row can't wait for a message that never comes.
            logger.exception("Could not requeue post archive request %s", request_id)

    logger.warning(
        "Post archive request %s failed: %s",
        request_id,
        exc,
        exc_info=exc,
    )
    archive_request.mark_failed(exc)
    return {
        "success": False,
        "request_id": request_id,
        "error_code": archive_request.error_code,
    }

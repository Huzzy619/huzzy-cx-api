"""Convert uploaded documents. The work is in ``knowledge_conversion``."""

from asgiref.sync import async_to_sync

from apps.common.tasks import shared_task
from apps.integrations.services.knowledge import conversion as knowledge_conversion

_MAX_RETRIES = 5
_FIRST_POLL_SECONDS = 5
_POLL_STEP_SECONDS = 5
_MAX_POLL_SECONDS = 30
_MAX_RETRY_SECONDS = 60


def _retry_delay(attempt: int) -> int:
    return min(5 * 2**attempt, _MAX_RETRY_SECONDS)


@shared_task
def convert_knowledge_document(document_id: str, attempt: int = 0) -> None:
    try:
        task_id = async_to_sync(knowledge_conversion.start_conversion)(document_id)
    except knowledge_conversion.Retryable as exc:
        if attempt >= _MAX_RETRIES:
            async_to_sync(knowledge_conversion.fail_conversion)(document_id, exc.code)
            return

        convert_knowledge_document.apply_async(
            args=[document_id, attempt + 1], countdown=_retry_delay(attempt)
        )
        return

    if task_id:
        poll_knowledge_conversion.apply_async(
            args=[document_id, task_id, _FIRST_POLL_SECONDS, 0],
            countdown=_FIRST_POLL_SECONDS,
        )


@shared_task
def poll_knowledge_conversion(
    document_id: str,
    task_id: str,
    delay: int = _FIRST_POLL_SECONDS,
    attempt: int = 0,
) -> None:
    try:
        again = async_to_sync(knowledge_conversion.poll_conversion)(
            document_id, task_id
        )
    except knowledge_conversion.Retryable as exc:
        if attempt >= _MAX_RETRIES:
            async_to_sync(knowledge_conversion.fail_conversion)(document_id, exc.code)
            return

        poll_knowledge_conversion.apply_async(
            args=[document_id, task_id, delay, attempt + 1],
            countdown=_retry_delay(attempt),
        )
        return

    if again:
        wait = min(delay + _POLL_STEP_SECONDS, _MAX_POLL_SECONDS)
        # A good answer resets the count of consecutive failures.
        poll_knowledge_conversion.apply_async(
            args=[document_id, task_id, wait, 0], countdown=wait
        )


@shared_task
def sweep_stale_conversions() -> int:
    return async_to_sync(knowledge_conversion.sweep_stale_conversions)()

"""Ask Kora housekeeping. The work is in ``apps.assistant.index``."""

from asgiref.sync import async_to_sync

from apps.common.tasks import shared_task


@shared_task
def index_recent_conversations(limit: int = 50) -> dict:
    from apps.assistant.index.sweep import index_recent

    return async_to_sync(index_recent)(limit)


@shared_task
def refresh_live_summaries() -> dict:
    """Rolling summaries of watched live conversations (ASK-CI-42)."""

    from apps.assistant.live.summary import refresh_watched

    return async_to_sync(refresh_watched)()


@shared_task
def deliver_due_reminders() -> int:
    """Reminders Ask Kora set, sent when due (AK07 ``create_reminder``)."""

    from apps.assistant.services.personal.reminders import (
        deliver_due_reminders as deliver,
    )

    return async_to_sync(deliver)()


@shared_task
def revert_due_steps() -> int:
    """Changes made "until" a time, reverted when it comes (AK08)."""

    from apps.assistant.plans.reverts import revert_due_steps as revert

    return async_to_sync(revert)()


@shared_task
def dispatch_daily_insights() -> int:
    """Start the daily insight digests that are due (AK10)."""

    from apps.assistant.insights.dispatch import dispatch_due

    return async_to_sync(dispatch_due)()

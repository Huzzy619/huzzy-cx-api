"""Celery delivery for notifications and transactional messages."""

import logging

from asgiref.sync import async_to_sync
from django.conf import settings
from django.utils import timezone

from apps.common.tasks import shared_task

logger = logging.getLogger(__name__)


@shared_task(name="notifications.dispatch")
def dispatch_notification(inbox_item_id: str, organisation_id: str) -> dict:
    from apps.notifications.services.delivery.dispatch import deliver_notification

    return async_to_sync(deliver_notification)(
        inbox_item_id=inbox_item_id,
        organisation_id=organisation_id,
    )


def _retry_countdown(retries: int) -> int:
    return min(30 * (2**retries), 1800)


@shared_task(bind=True, name="notifications.deliver_message", max_retries=None)
def deliver_message(
    self, log_id: str, channel: str, contact: str, config: dict, data: dict
) -> str | None:
    from apps.notifications.messaging.exceptions import ProviderError
    from apps.notifications.messaging.notifications.manager import (
        deliver_now,
        mark_failed,
    )

    try:
        log = deliver_now(
            log_id=log_id, channel=channel, contact=contact, config=config, data=data
        )
    except ProviderError as exc:
        limit = int(getattr(settings, "MESSAGING_MAX_RETRIES", 5))
        if self.request.is_eager or self.request.retries >= limit:
            mark_failed(log_id, str(exc))
            logger.error("message delivery failed log=%s channel=%s", log_id, channel)
            return None

        raise self.retry(
            exc=exc, countdown=_retry_countdown(self.request.retries)
        ) from exc

    return log.status if log else None


@shared_task(name="notifications.purge")
def purge_expired_notifications() -> int:
    from apps.notifications.models import NotificationInboxItem

    now = timezone.now()

    oldest = (
        NotificationInboxItem.objects.filter(read_at__isnull=True)
        .order_by("created_at")
        .values_list("created_at", flat=True)
        .first()
    )
    if oldest is not None:
        age = (now - oldest).total_seconds()
        logger.info("notification unread_age_seconds=%.0f", age)

    deleted, _detail = NotificationInboxItem.objects.filter(expires_at__lt=now).delete()
    return deleted


@shared_task(name="notifications.escalation_email")
def send_escalation_email(voice_session_id: str, reason: str) -> int:
    from apps.voice_agents.services.handoff.escalation_email import (
        send_escalation_email_now,
    )

    return async_to_sync(send_escalation_email_now)(
        voice_session_id=voice_session_id, reason=reason
    )

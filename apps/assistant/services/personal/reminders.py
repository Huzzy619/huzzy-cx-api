"""Reminders Kora set (the ``create_reminder`` tool): delivered to the
user's notifications when due, by a beat task every 30 seconds."""

import logging

from django.utils import timezone

from apps.assistant.models import AssistantReminder
from apps.assistant.services.personal.inbox import send_to_inbox

logger = logging.getLogger(__name__)

REMINDER_EVENT = "assistant.reminder"
BATCH = 100


async def deliver_due_reminders() -> int:
    """Send every reminder that is due and not sent yet. Returns how many.

    Each is marked sent first (a conditional update), so two workers never
    send the same reminder twice."""

    sent = 0
    due = AssistantReminder.objects.filter(
        delivered_at__isnull=True, remind_at__lte=timezone.now()
    ).order_by("remind_at")[:BATCH]
    async for reminder in due:
        claimed = await AssistantReminder.objects.filter(
            pk=reminder.pk, delivered_at__isnull=True
        ).aupdate(delivered_at=timezone.now())
        if not claimed:
            continue

        await send_to_inbox(
            organisation_id=reminder.organisation_id,
            user_id=reminder.user_id,
            title="Reminder from Ask Kora",
            body=reminder.text,
            payload={"event_type": REMINDER_EVENT, "reminder_id": str(reminder.id)},
        )

        sent += 1

    if sent:
        logger.info("assistant reminders sent=%s", sent)

    return sent

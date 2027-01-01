"""Send SMS, email and push for one inbox item.

A sent dispatch row is the guard. A second call returns that result and does
not call the provider again.
"""

import logging
from datetime import datetime

from django.conf import settings
from django.utils import timezone

from apps.common.cache import cache
from apps.common.exceptions import NotFoundError
from apps.integrations.services.telemetry import capture_event
from apps.notifications.messaging.context import frontend_url
from apps.notifications.messaging.email.guard import SUPPRESSED_MESSAGE_ID
from apps.notifications.messaging.exceptions import RecipientSuppressed
from apps.notifications.models import (
    NotificationDispatch,
    NotificationInboxItem,
    NotificationPreference,
    NotificationRule,
)
from apps.notifications.services.delivery.providers import (
    ProviderError,
    send_email,
    send_sms,
)
from apps.notifications.services.delivery.push import push_inbox_item
from apps.notifications.services.rules.text import mask_digits

logger = logging.getLogger(__name__)


async def deliver_notification(*, inbox_item_id, organisation_id) -> dict:
    """Send an inbox item on each channel its rule asks for, and always by push.

    Every channel is tried before a failure is raised. The retry skips the ones
    that were sent.
    """

    item = await (
        NotificationInboxItem.objects.select_related("user", "rule")
        .filter(pk=inbox_item_id, organisation_id=organisation_id)
        .afirst()
    )
    if item is None:
        raise NotFoundError("Notification not found.")

    channels = list((item.rule.channels if item.rule else None) or [])
    # Push needs no rule opt-in: the phone's registration and the user's push
    # preference decide (MOB-BE-31). Rules may still list it explicitly.
    if NotificationDispatch.Channel.PUSH not in channels:
        channels.append(NotificationDispatch.Channel.PUSH)

    results = []
    failed = False
    for channel in channels:
        if channel not in {
            NotificationDispatch.Channel.SMS,
            NotificationDispatch.Channel.EMAIL,
            NotificationDispatch.Channel.PUSH,
        }:
            continue

        outcome, provider_failed = await _deliver_channel(item, channel)
        results.append(outcome)
        failed = failed or provider_failed

    if failed:
        raise ProviderError("notification provider failed")

    return {"inbox_item_id": str(item.id), "results": results}


async def _deliver_channel(
    item: NotificationInboxItem, channel: str
) -> tuple[dict, bool]:
    """Send on one channel and return the outcome, and whether the provider failed.

    Only a provider failure is worth a retry. Opt-outs, quiet hours, the SMS budget
    and blocked recipients are recorded as skipped. Long digit strings are masked,
    because texts and emails leave our control.
    """

    row, _created = await NotificationDispatch.objects.aget_or_create(
        inbox_item=item,
        channel=channel,
        defaults={"status": NotificationDispatch.Status.PENDING},
    )
    if row.status == NotificationDispatch.Status.SENT:
        return _outcome(row), False

    preference = await NotificationPreference.objects.filter(
        organisation_id=item.organisation_id,
        user_id=item.user_id,
    ).afirst()
    skip = _skip_reason(item, channel, preference)
    if skip:
        status = NotificationDispatch.Status.SKIPPED
        return await _finish(item, row, status, skip), False

    if channel == NotificationDispatch.Channel.PUSH:
        return await _deliver_push(item, row, preference)

    body = mask_digits(item.body)[:480]

    try:
        if channel == NotificationDispatch.Channel.SMS:
            if not await _sms_budget(item.organisation_id):
                status = NotificationDispatch.Status.SKIPPED
                return await _finish(item, row, status, "budget"), False
            provider, message_id = await send_sms(
                to=item.user.phone_number or "", body=body
            )
        else:
            provider, message_id = await send_email(
                to=item.user.email,
                subject=mask_digits(item.title)[:120],
                body=body,
                context={
                    "first_name": _first_name(item.user.full_name),
                    "severity": item.rule.severity if item.rule else "",
                    "action_url": frontend_url("app"),
                },
            )
    except RecipientSuppressed as exc:
        status = NotificationDispatch.Status.SKIPPED
        return await _finish(item, row, status, exc.reason), False
    except ProviderError:
        return await _finish(item, row, NotificationDispatch.Status.FAILED), True

    if message_id == SUPPRESSED_MESSAGE_ID:
        status = NotificationDispatch.Status.SKIPPED
        return await _finish(item, row, status, "test-domain"), False

    status = NotificationDispatch.Status.SENT
    return await _finish(item, row, status, provider, message_id), False


async def _finish(
    item: NotificationInboxItem,
    row: NotificationDispatch,
    status: str,
    provider: str | None = None,
    message_id: str | None = None,
) -> dict:
    row.status = status
    fields = ["status", "updated_at"]

    if provider is not None:
        row.provider = provider
        fields.append("provider")

    if message_id is not None:
        row.provider_message_id = message_id
        fields.append("provider_message_id")

    await row.asave(update_fields=fields)
    await _observe(item, row.channel, row.status)

    return _outcome(row)


def _first_name(full_name: str) -> str:
    return (full_name or "").strip().split(" ")[0] or "there"


async def _deliver_push(
    item: NotificationInboxItem,
    row: NotificationDispatch,
    preference: NotificationPreference | None,
) -> tuple[dict, bool]:
    outcome = await push_inbox_item(item, preference)
    if isinstance(outcome, str):
        status = NotificationDispatch.Status.SKIPPED
        return await _finish(item, row, status, outcome), False

    if outcome.sent:
        status = NotificationDispatch.Status.SENT
        message_id = ",".join(outcome.message_ids)[:120]
        return await _finish(item, row, status, outcome.provider, message_id), False

    if outcome.failed:
        # Transient: let the outbox retry the dispatch.
        return await _finish(item, row, NotificationDispatch.Status.FAILED), True

    status = NotificationDispatch.Status.SKIPPED
    return await _finish(item, row, status, "invalid-token"), False


def _skip_reason(item, channel: str, preference: NotificationPreference | None) -> str:
    """Why this person should not get this now, or empty.

    Urgent alerts ignore quiet hours but never an opt-out.
    """

    urgent = bool(item.rule and item.rule.severity == NotificationRule.Severity.URGENT)
    if preference and not urgent and _in_quiet_hours(preference, timezone.now()):
        return "quiet-hours"

    if channel == NotificationDispatch.Channel.SMS:
        if preference and preference.sms_opt_out:
            return "opt-out"
        if not item.user.phone_number:
            return "no-phone"

    if (
        channel == NotificationDispatch.Channel.EMAIL
        and preference
        and preference.email_opt_out
    ):
        return "opt-out"

    return ""


def _in_quiet_hours(preference: NotificationPreference, now: datetime) -> bool:
    start = preference.quiet_start
    end = preference.quiet_end
    if start is None or end is None:
        return False

    current = now.time()

    if start <= end:
        return start <= current < end

    return current >= start or current < end


async def _sms_budget(organisation_id) -> bool:
    cap = int(getattr(settings, "NOTIFY_SMS_DAILY_CAP", 0) or 0)
    if cap <= 0:
        return True

    day = timezone.now().date().isoformat()
    key = f"notify:sms:{organisation_id}:{day}"

    try:
        count = await cache.aincr(key)
    except ValueError:
        await cache.aset(key, 1, timeout=86400)
        count = 1

    if count > cap:
        logger.error(
            "notification sms budget exhausted organisation=%s count=%s cap=%s",
            organisation_id,
            count,
            cap,
        )
        return False

    return True


async def _observe(item: NotificationInboxItem, channel: str, status: str) -> None:
    await capture_event(
        "notification_dispatched",
        {
            "organisation_id": str(item.organisation_id),
            "channel": channel,
            "status": status,
            "inbox_item_id": str(item.id),
        },
    )


def _outcome(row: NotificationDispatch) -> dict:
    return {
        "channel": row.channel,
        "status": row.status,
        "provider_message_id": row.provider_message_id,
    }

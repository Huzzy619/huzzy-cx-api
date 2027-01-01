"""Push delivery for inbox items (MOB-BE-31/32, MOB-PUSH-01…30).

One inbox item → one push per enabled ``PushDevice`` of the recipient, for this
deployment's app environment (dev guard, MOB-PUSH-07). Payloads carry ids and
generic text unless the user opted in to lock-screen details (MOB-PUSH-20).
Invalid tokens are disabled at once; transient failures count up and a device
backs off after three in a row (MOB-PUSH-04).
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from django.conf import settings
from django.db.models import F
from django.utils import timezone

from apps.notifications.messaging.exceptions import InvalidPushToken, ProviderError
from apps.notifications.messaging.push.factory import PushNotificationSenderFactory
from apps.notifications.models import (
    NotificationInboxItem,
    NotificationPreference,
    NotificationRule,
    PushDevice,
)

logger = logging.getLogger(__name__)

PAYLOAD_VERSION = 1
MAX_TRANSIENT_FAILURES = 3
BACKOFF = timedelta(minutes=30)

# Class per notification type (MOB-PUSH-10). Types not listed fall back to the
# rule's severity, so a new rule never goes out unclassified.
TIME_SENSITIVE = "time_sensitive"
STANDARD = "standard"
PASSIVE = "passive"
# Voice-offer rings and their cancellations (M08): data-only, always high priority.
RING = "ring"
CLASSES = (TIME_SENSITIVE, STANDARD, PASSIVE)

CLASS_BY_TYPE: dict[str, str] = {
    "interaction.overflow": TIME_SENSITIVE,
    "high_risk_action.pending_approval": TIME_SENSITIVE,
    "intervention.started": TIME_SENSITIVE,
    "queue.sla_breached": TIME_SENSITIVE,
    "session.new_device": TIME_SENSITIVE,
    "tool.enabled": STANDARD,
    "membership.invited": STANDARD,
    "campaign.completed": STANDARD,
    "quality.review_ready": STANDARD,
    "billing.low_balance": PASSIVE,
    "billing.ai_messaging_allowance": PASSIVE,
    "billing.invoice_ready": PASSIVE,
    "report.daily_summary": PASSIVE,
}
CLASS_BY_SEVERITY: dict[str, str] = {
    NotificationRule.Severity.URGENT: TIME_SENSITIVE,
    NotificationRule.Severity.HIGH: TIME_SENSITIVE,
    NotificationRule.Severity.NORMAL: STANDARD,
    NotificationRule.Severity.LOW: PASSIVE,
}
# The app maps class → Android channel / iOS interruption level and category.
ANDROID_CHANNEL = {
    RING: "calls",
    TIME_SENSITIVE: "urgent",
    STANDARD: "updates",
    PASSIVE: "digest",
}
IOS_LEVEL = {
    RING: "time-sensitive",
    TIME_SENSITIVE: "time-sensitive",
    STANDARD: "active",
    PASSIVE: "passive",
}
GENERIC_TITLE = {
    TIME_SENSITIVE: "Kora needs your attention",
    STANDARD: "New update in Kora",
    PASSIVE: "Kora",
}


def classify(event_type: str, severity: str | None) -> str:
    if event_type in CLASS_BY_TYPE:
        return CLASS_BY_TYPE[event_type]
    return CLASS_BY_SEVERITY.get(severity or "", STANDARD)


def route_for(event_type: str, payload: dict) -> str:
    """App route (``kora://…``, MOB-IA-32); the app maps it like a web link."""

    interaction = payload.get("interaction_id") or (
        payload.get("aggregate_id") if event_type.startswith("interaction.") else None
    )
    if interaction:
        return f"kora://app/interactions/{interaction}"

    if event_type.startswith("high_risk_action."):
        action = payload.get("request_id") or payload.get("aggregate_id")
        if action:
            return f"kora://app/supervisor/approvals/{action}"

    if event_type.startswith("queue."):
        return "kora://app/supervisor"  # the web Floor; the app opens its Floor tab
    if event_type.startswith("assistant.insight."):
        return "kora://app/reports"  # the daily insights digest (AK10)

    return "kora://app/notifications"


@dataclass
class PushMessage:
    """Provider-neutral message; the FCM handler turns it into HTTP v1 JSON."""

    title: str
    body: str
    data: dict[str, str]
    push_class: str
    collapse_key: str | None = None
    ttl_seconds: int | None = None
    badge: int | None = None
    category: str | None = None
    data_only: bool = False
    extra: dict = field(default_factory=dict)


def build_message(
    item: NotificationInboxItem,
    *,
    event_type: str,
    severity: str | None,
    details: bool,
    badge: int | None,
    now: datetime | None = None,
) -> PushMessage:
    """Build the push message for an inbox item.

    Names and details appear only when the person allows them on the lock screen.
    Otherwise a general title is used and the app loads the rest. The message
    expires with the item, so a stale approval does not arrive late.
    """

    push_class = classify(event_type, severity)
    payload = item.payload or {}
    expires_at = item.expires_at
    now = now or timezone.now()
    ttl = max(int((expires_at - now).total_seconds()), 0) if expires_at else None

    ids = {
        key: str(value)
        for key, value in payload.items()
        if key.endswith("_id") and isinstance(value, (str, int)) and value
    }

    data = {
        "v": str(PAYLOAD_VERSION),
        "type": event_type,
        "class": push_class,
        "org": str(item.organisation_id),
        "inbox_id": str(item.id),
        "route": route_for(event_type, payload),
        **{f"id_{key}": value for key, value in ids.items()},
    }

    if expires_at:
        data["expires_at"] = expires_at.isoformat()

    title = item.title if details else GENERIC_TITLE[push_class]
    body = item.body if details else ""
    approval = event_type == APPROVAL_EVENT and payload.get("request_id")

    return PushMessage(
        title=title[:120],
        body=body[:240],
        data=data,
        push_class=push_class,
        # One banner per approval request on every phone (M10).
        collapse_key=(
            approval_collapse_key(payload["request_id"])
            if approval
            else f"inbox:{item.id}"
        ),
        ttl_seconds=ttl,
        badge=badge,
        category=APPROVAL_CATEGORY if approval else "ALERT",
    )


# --- Approvals (M10) ----------------------------------------------------------------
#
# Review opens the app; Reject runs in the background on an unlocked phone.

APPROVAL_EVENT = "high_risk_action.pending_approval"
APPROVAL_CATEGORY = "APPROVAL"


def approval_collapse_key(request_id) -> str:
    return f"approval:{request_id}"


def approval_closed_message(*, organisation_id, request_id, title: str) -> PushMessage:
    """Replaces the approval banner once someone else decided or it expired."""

    return PushMessage(
        title=title[:120],
        body="",
        data={
            "v": str(PAYLOAD_VERSION),
            "type": "approval.decided",
            "class": PASSIVE,
            "org": str(organisation_id),
            "route": f"kora://app/supervisor/approvals/{request_id}",
            "id_request_id": str(request_id),
        },
        push_class=PASSIVE,
        collapse_key=approval_collapse_key(request_id),
        ttl_seconds=60 * 60,
    )


async def push_approval_closed(*, user_id, organisation_id, request_id, title: str):
    devices = await _live_devices(user_id)
    if not devices:
        return "no-device"

    return await _send(
        devices,
        approval_closed_message(
            organisation_id=organisation_id, request_id=request_id, title=title
        ),
    )


def session_revoked_message(device_session_id: str) -> PushMessage:
    """Silent push: the phone refreshes, gets 401 and signs itself out."""

    return PushMessage(
        title="",
        body="",
        data={
            "v": str(PAYLOAD_VERSION),
            "type": "session.revoked",
            "class": PASSIVE,
            "device_session_id": device_session_id,
        },
        push_class=PASSIVE,
        data_only=True,
        ttl_seconds=24 * 3600,
    )


def app_environment() -> str:
    return getattr(settings, "PUSH_APP_ENVIRONMENT", "production")


async def _live_devices(
    user_id, *, device_session_id=None, token_kind=PushDevice.TokenKind.FCM
) -> list[PushDevice]:
    rows = PushDevice.objects.filter(
        user_id=user_id,
        enabled=True,
        token_kind=token_kind,
        app_environment=app_environment(),
        device_session__revoked_at__isnull=True,
    )

    if device_session_id is not None:
        rows = rows.filter(device_session_id=device_session_id)

    backoff_cut = timezone.now() - BACKOFF
    return [
        row
        async for row in rows
        if row.failure_count < MAX_TRANSIENT_FAILURES
        or (row.last_failure_at and row.last_failure_at < backoff_cut)
    ]


async def live_device(
    user_id, device_session_id, *, token_kind=PushDevice.TokenKind.FCM
) -> PushDevice | None:
    """The working token of this kind for one phone, if it has one."""

    devices = await _live_devices(
        user_id, device_session_id=device_session_id, token_kind=token_kind
    )
    return devices[0] if devices else None


async def _unread_count(item: NotificationInboxItem) -> int:
    return await NotificationInboxItem.objects.filter(
        organisation_id=item.organisation_id,
        user_id=item.user_id,
        read_at__isnull=True,
    ).acount()


@dataclass
class PushResult:
    sent: int = 0
    invalid: int = 0
    failed: int = 0
    provider: str = ""
    message_ids: list[str] = field(default_factory=list)


async def _send(
    devices: list[PushDevice], message: PushMessage, handler=None
) -> PushResult:
    handler = handler or PushNotificationSenderFactory.get_push_provider()
    result = PushResult(provider=handler.name)
    for device in devices:
        try:
            message_id = await asyncio.to_thread(handler.send, device, message)
        except InvalidPushToken:
            result.invalid += 1
            await PushDevice.objects.filter(pk=device.pk).aupdate(
                enabled=False, last_failure_at=timezone.now()
            )
            logger.info("push token invalid; disabled device=%s", device.pk)
            continue
        except ProviderError:
            result.failed += 1
            await PushDevice.objects.filter(pk=device.pk).aupdate(
                failure_count=F("failure_count") + 1, last_failure_at=timezone.now()
            )
            continue

        result.sent += 1
        result.message_ids.append(message_id)

        if device.failure_count:
            await PushDevice.objects.filter(pk=device.pk).aupdate(failure_count=0)

    return result


async def push_inbox_item(
    item: NotificationInboxItem, preference: NotificationPreference | None
) -> PushResult | str:
    """Send an inbox item. Returns a skip reason (str) or the result."""

    if preference and preference.push_opt_out:
        return "opt-out"

    devices = await _live_devices(item.user_id)
    if not devices:
        return "no-device"

    rule = item.rule
    event_type = str((item.payload or {}).get("event_type") or "") or (
        rule.event_type if rule else ""
    )
    message = build_message(
        item,
        event_type=event_type,
        severity=rule.severity if rule else None,
        details=bool(preference and preference.lock_screen_details),
        badge=await _unread_count(item),
    )

    return await _send(devices, message)


async def push_session_revoked(user_id, device_session_id) -> PushResult:
    """Silent push to the revoked device, then disable its tokens. The session is
    already revoked, so this is the one send that ignores that filter."""

    devices = [
        row
        async for row in PushDevice.objects.filter(
            user_id=user_id,
            device_session_id=device_session_id,
            enabled=True,
            token_kind=PushDevice.TokenKind.FCM,
            app_environment=app_environment(),
        )
    ]

    result = await _send(devices, session_revoked_message(str(device_session_id)))
    await PushDevice.objects.filter(device_session_id=device_session_id).aupdate(
        enabled=False
    )

    return result


# --- Desk offers (MOB-BE-41) ------------------------------------------------------

OFFER_CATEGORY = "OFFER_DIGITAL"
_OFFER_TARGETS_TTL = 15 * 60
CHANNEL_WORD = {
    "voice": "call",
    "whatsapp": "WhatsApp",
    "webchat": "web chat",
    "instagram": "Instagram",
    "discord": "Discord",
    "tiktok": "TikTok",
}
CLOSED_TITLE = {
    "accepted": "Escalation accepted",
    "declined": "Escalation declined",
    "expired": "Escalation expired",
    "cancelled": "Escalation withdrawn",
}


def offer_collapse_key(assignment_id) -> str:
    return f"offer:{assignment_id}"


def offer_message(
    *,
    organisation_id,
    assignment_id,
    interaction_id,
    channel: str,
    queue_name: str,
    expires_at: datetime,
    details: str = "",
    now: datetime | None = None,
) -> PushMessage:
    """Time-sensitive offer with Accept / Decline. The lock screen shows the
    channel and queue only, unless the agent opted in to details (MOB-PUSH-20)."""

    now = now or timezone.now()
    word = CHANNEL_WORD.get(channel, "digital")
    title = f"New {word} escalation" + (f" · {queue_name}" if queue_name else "")
    ttl = max(int((expires_at - now).total_seconds()), 1)

    return PushMessage(
        title=title[:120],
        body=details[:240],
        data={
            "v": str(PAYLOAD_VERSION),
            "type": "offer.created",
            "class": TIME_SENSITIVE,
            "org": str(organisation_id),
            "route": "kora://app/workspace/omnichannel",
            "id_assignment_id": str(assignment_id),
            "id_interaction_id": str(interaction_id),
            "expires_at": expires_at.isoformat(),
        },
        push_class=TIME_SENSITIVE,
        collapse_key=offer_collapse_key(assignment_id),
        ttl_seconds=ttl,
        category=OFFER_CATEGORY,
    )


def offer_closed_message(*, organisation_id, assignment_id, reason: str) -> PushMessage:
    """Same collapse id as the offer, so the banner is replaced on every phone."""

    return PushMessage(
        title=CLOSED_TITLE.get(reason, CLOSED_TITLE["cancelled"]),
        body="",
        data={
            "v": str(PAYLOAD_VERSION),
            "type": "offer.closed",
            "class": PASSIVE,
            "org": str(organisation_id),
            "reason": reason,
            "route": "kora://app/workspace/omnichannel",
            "id_assignment_id": str(assignment_id),
        },
        push_class=PASSIVE,
        collapse_key=offer_collapse_key(assignment_id),
        ttl_seconds=10 * 60,
    )


def _targets_key(assignment_id) -> str:
    return f"push:offer-targets:{assignment_id}"


async def push_offer(*, user_id, device_session_ids: list[str], message: PushMessage):
    """Send to the agent's ringable phones and remember them for the replacement."""

    from apps.common.cache import cache

    if not device_session_ids:
        return "no-device"

    devices = [
        device
        for device in await _live_devices(user_id)
        if str(device.device_session_id) in set(device_session_ids)
    ]
    if not devices:
        return "no-device"

    await cache.aset(
        _targets_key(message.data["id_assignment_id"]),
        [str(d.device_session_id) for d in devices],
        timeout=_OFFER_TARGETS_TTL,
    )

    return await _send(devices, message)


async def push_offer_closed(
    *, user_id, organisation_id, assignment_id, reason: str, except_session=None
):
    from apps.common.cache import cache

    sessions = await cache.aget(_targets_key(assignment_id)) or []
    await cache.adelete(_targets_key(assignment_id))
    sessions = [s for s in sessions if s != str(except_session or "")]
    if not sessions:
        return "no-device"

    devices = [
        device
        for device in await _live_devices(user_id)
        if str(device.device_session_id) in set(sessions)
    ]
    if not devices:
        return "no-device"

    return await _send(
        devices,
        offer_closed_message(
            organisation_id=organisation_id, assignment_id=assignment_id, reason=reason
        ),
    )


# --- Voice rings (M08) -------------------------------------------------------------
#
# A ring makes the phone show a real incoming call (CallKit / ConnectionService).
# iPhones get it as an APNs VoIP push, Android phones as a high-priority FCM data
# message. The payload holds everything the call screen needs, so the phone can
# ring before it has any network of its own.


def ring_message(
    *,
    ring_id,
    organisation_id,
    assignment_id,
    interaction_id,
    caller_label: str,
    expires_at: datetime,
    now: datetime | None = None,
) -> PushMessage:
    now = now or timezone.now()
    return PushMessage(
        title="",
        body="",
        data={
            "v": str(PAYLOAD_VERSION),
            "type": "call.ring",
            "class": RING,
            "org": str(organisation_id),
            "ring_id": str(ring_id),
            "id_assignment_id": str(assignment_id),
            "id_interaction_id": str(interaction_id),
            "caller": caller_label[:80],
            "expires_at": expires_at.isoformat(),
        },
        push_class=RING,
        data_only=True,
        ttl_seconds=max(int((expires_at - now).total_seconds()), 1),
    )


def ring_cancelled_message(*, ring_id, organisation_id, reason: str) -> PushMessage:
    """Stops a ring. A normal (FCM) push: a VoIP push here would have to show a call."""

    return PushMessage(
        title="",
        body="",
        data={
            "v": str(PAYLOAD_VERSION),
            "type": "call.ring_cancelled",
            "class": RING,
            "org": str(organisation_id),
            "ring_id": str(ring_id),
            "reason": reason,
        },
        push_class=RING,
        data_only=True,
        ttl_seconds=60,
    )


async def ring_device(device: PushDevice, message: PushMessage) -> PushResult:
    """Send a ring to one device, through APNs VoIP or FCM depending on its token."""

    handler = None

    if device.token_kind == PushDevice.TokenKind.APNS_VOIP:
        handler = PushNotificationSenderFactory.get_voip_provider()

    return await _send([device], message, handler=handler)

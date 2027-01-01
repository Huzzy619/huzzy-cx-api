"""Home and Reports for the phone in one request each (M11, MOB-BE-52).

Each block reuses the figures the web console shows (S27 analytics, the S19
floor, approvals, billing), so the phone and web agree for the same period.
A block the caller's role can't see is left out, never zeroed.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from django.conf import settings
from django.utils import timezone

from apps.actions.models import ActionRequest
from apps.audit.models import AuditEvent
from apps.billing.models import OrgCreditWallet
from apps.common.permissions import Permission
from apps.common.security import SecurityContext
from apps.identity.models import OrganisationMembership, User
from apps.integrations.models import IntegrationSource
from apps.interactions.analytics import metrics
from apps.messaging.models import MessagingChannel
from apps.organisations.models import Organisation
from apps.telephony.models import InboundDid, SipTrunk, WhatsAppVoiceConnection

PERIOD_BUCKETS = {"7d": 7, "30d": 30}
PERIOD_DAYS = {"7d": 7, "30d": 30}
# Escalations up this many points on the previous period is worth a look (FLEET-14).
ESCALATION_RISE = 10
ABANDONED_HIGH = 10
RECENT_CHANGES = 5


@dataclass(frozen=True)
class Window:
    period: str
    timezone: str
    start: datetime
    end: datetime
    buckets: int


def window(period: str, tz_name: str, now: datetime | None = None) -> Window:
    """``today`` starts at midnight in the organisation's time zone; ``7d`` and
    ``30d`` are the last 7 or 30 days up to now, as on web Overview."""

    end = now or timezone.now()

    if period == "today":
        local = end.astimezone(ZoneInfo(tz_name))
        start = local.replace(hour=0, minute=0, second=0, microsecond=0)
        hours = math.ceil((end - start).total_seconds() / 3600)

        return Window(period, tz_name, start, end, max(1, min(hours, 24)))

    start = end - timedelta(days=PERIOD_DAYS[period])
    return Window(period, tz_name, start, end, PERIOD_BUCKETS[period])


async def fleet(organisation_id, win: Window) -> dict:
    span = win.end - win.start
    current = await metrics.summary(organisation_id, win.start, win.end)
    previous = await metrics.summary(organisation_id, win.start - span, win.start)

    keys = (
        "conversations",
        "ai_resolved_rate",
        "escalated_rate",
        "abandoned_rate",
        "avg_handle_seconds",
    )

    change = metrics.delta(current, previous)

    return {
        **current,
        "delta": {key: change.get(key) for key in keys},
        "series": await metrics.series(
            organisation_id, win.start, win.end, buckets=win.buckets
        ),
    }


async def approvals_pending(organisation_id) -> int:
    return await ActionRequest.objects.filter(
        organisation_id=organisation_id,
        status=ActionRequest.Status.PENDING_APPROVAL,
    ).acount()


async def credits(organisation_id) -> dict:
    wallet = await OrgCreditWallet.objects.filter(
        organisation_id=organisation_id
    ).afirst()
    balance = wallet.balance if wallet else 0
    return {"balance": balance, "low": balance < settings.BILLING_LOW_BALANCE_THRESHOLD}


def _health(status: str) -> str:
    if status == "active":
        return "ok"
    if status == "error":
        return "down"

    return "attention"


HEALTH_ORDER = {"down": 0, "attention": 1, "ok": 2}


def _channel(kind: str, row) -> dict:
    """One switched-on channel: a messaging channel, SIP trunk or WhatsApp calling."""

    return {
        "kind": kind,
        "name": row.name,
        "health": _health(row.status),
        "detail": "" if row.status == "active" else row.get_status_display(),
    }


async def channels(organisation_id) -> list[dict]:
    """Every channel that is switched on, problems first."""

    out = [
        _channel(row.channel_type, row)
        async for row in MessagingChannel.objects.filter(
            organisation_id=organisation_id
        ).exclude(status=MessagingChannel.Status.DISABLED)
    ]

    out += [
        _channel("voice", row)
        async for row in SipTrunk.objects.filter(
            organisation_id=organisation_id
        ).exclude(status=SipTrunk.Status.DISABLED)
    ]

    out += [
        _channel("whatsapp_voice", row)
        async for row in WhatsAppVoiceConnection.objects.filter(
            organisation_id=organisation_id
        ).exclude(status=WhatsAppVoiceConnection.Status.DISABLED)
    ]

    return sorted(out, key=lambda row: HEALTH_ORDER[row["health"]])


def top_issue(
    *,
    fleet_: dict | None,
    channels_: list[dict],
    credits_: dict | None,
    approvals: int | None,
) -> dict | None:
    """One issue, most urgent first: a channel down, credits low, approvals
    waiting, then escalations or abandonment rising (FLEET-14 on web)."""

    down = [row for row in channels_ if row["health"] == "down"]
    if down:
        return {
            "kind": "channel_down",
            "title": f"{down[0]['name']} isn't working",
            "detail": "Customers can't reach you on this channel.",
            "action_label": "Fix on web",
            "target": "web",
            "path": "/app/settings/messaging"
            if down[0]["kind"] not in {"voice", "whatsapp_voice"}
            else "/app/settings/telephony",
        }

    if credits_ and credits_["low"]:
        return {
            "kind": "credits_low",
            "title": "Credits are running low",
            "detail": f"{credits_['balance']:,} credits left.",
            "action_label": "Top up on web",
            "target": "web",
            "path": "/app/settings/billing",
        }

    if approvals:
        noun = "approval" if approvals == 1 else "approvals"
        return {
            "kind": "approvals",
            "title": f"{approvals} {noun} waiting",
            "detail": "Refunds and other high-risk actions wait for a decision.",
            "action_label": "Review",
            "target": "app",
            "path": "/approvals",
        }

    if fleet_:
        rise = fleet_["delta"].get("escalated_rate") or 0
        if rise >= ESCALATION_RISE:
            return {
                "kind": "escalations_up",
                "title": f"Escalations are up {round(rise)} points",
                "detail": "More conversations needed a person than last period.",
                "action_label": "See escalations",
                "target": "app",
                "path": "/conversations?view=escalated",
            }

        if (fleet_.get("abandoned_rate") or 0) >= ABANDONED_HIGH:
            return {
                "kind": "abandoned_high",
                "title": f"{round(fleet_['abandoned_rate'])}% of conversations "
                "were abandoned",
                "detail": "Customers left before they were helped.",
                "action_label": "See conversations",
                "target": "app",
                "path": "/conversations",
            }

    return None


async def workspace(organisation_id, auth: SecurityContext) -> dict:
    members = OrganisationMembership.objects.filter(organisation_id=organisation_id)
    can_retry = auth.has_permission(Permission.WORKFLOWS_PUBLISH)
    integrations = [
        {
            "id": str(source.id),
            "name": source.name,
            "health": {"connected": "ok", "error": "down"}.get(
                source.status, "attention"
            ),
            "last_checked_at": source.last_checked_at,
            "can_retry": can_retry and source.status != IntegrationSource.Status.DRAFT,
        }
        async for source in IntegrationSource.objects.filter(
            organisation_id=organisation_id
        ).order_by("name")
    ]

    return {
        "seats_active": await members.filter(
            status=OrganisationMembership.Status.ACTIVE
        ).acount(),
        "seats_invited": await members.filter(
            status=OrganisationMembership.Status.INVITED
        ).acount(),
        "numbers": await InboundDid.objects.filter(
            organisation_id=organisation_id, status=InboundDid.Status.ACTIVE
        ).acount(),
        "integrations": sorted(
            integrations, key=lambda row: HEALTH_ORDER[row["health"]]
        ),
        "recent_changes": await recent_changes(organisation_id),
    }


async def recent_changes(organisation_id) -> list[dict]:
    """The latest changes people made, in words: "Voice agent published"."""

    events = [
        event
        async for event in AuditEvent.objects.filter(
            organisation_id=organisation_id, actor_type=AuditEvent.ActorType.USER
        ).order_by("-occurred_at")[:RECENT_CHANGES]
    ]

    ids = {event.actor_id for event in events if event.actor_id}
    names = {
        str(pk): name
        async for pk, name in User.objects.filter(pk__in=ids).values_list(
            "id", "full_name"
        )
    }

    return [
        {
            "at": event.occurred_at,
            "actor": names.get(event.actor_id, "Someone"),
            "summary": _words(event.action),
        }
        for event in events
    ]


def _words(action: str) -> str:
    text = action.replace(".", " ").replace("_", " ").strip()
    return text[:1].upper() + text[1:]


async def home(auth: SecurityContext, period: str) -> dict:
    org = await Organisation.objects.aget(id=auth.organisation_id)
    win = window(period, org.timezone)
    can = auth.has_permission
    fleet_ = await fleet(org.id, win) if can(Permission.ANALYTICS_READ) else None
    credits_ = await credits(org.id) if can(Permission.BILLING_READ) else None
    approvals = (
        await approvals_pending(org.id) if can(Permission.APPROVALS_DECIDE) else None
    )
    channels_ = await channels(org.id) if can(Permission.ORGANISATIONS_READ) else []
    floor = None

    if can(Permission.FLOOR_READ):
        from apps.routing.services.floor import floor_metrics

        floor = (await floor_metrics(organisation_id=org.id))["kpis"]

    return {
        "period": win.period,
        "timezone": win.timezone,
        "start": win.start,
        "end": win.end,
        "top_issue": top_issue(
            fleet_=fleet_, channels_=channels_, credits_=credits_, approvals=approvals
        ),
        "fleet": fleet_,
        "floor": floor,
        "approvals_pending": approvals,
        "credits": credits_,
        "channels": channels_,
        "workspace": await workspace(org.id, auth)
        if can(Permission.WORKFORCE_MANAGE)
        else None,
    }


async def reports(auth: SecurityContext, period: str) -> dict:
    org = await Organisation.objects.aget(id=auth.organisation_id)
    win = window(period, org.timezone)
    reasons = await metrics.escalation_reasons(org.id, win.start, win.end)

    return {
        "period": win.period,
        "timezone": win.timezone,
        "start": win.start,
        "end": win.end,
        "fleet": await fleet(org.id, win),
        "reasons": [
            {"key": row["key"], "label": row["label"], "count": row["count"]}
            for row in reasons[:5]
        ],
    }

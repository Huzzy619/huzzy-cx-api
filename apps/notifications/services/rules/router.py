"""Match a published domain event to inbox rows and an offline cascade.

This runs in the outbox consumer, after the domain transaction has committed.
It does not start Temporal. Offline delivery is a new outbox row.
"""

import logging
import uuid
from datetime import timedelta

from django.utils import timezone

from apps.agents.models import WorkspaceClientSession
from apps.agents.presence import PresenceStatus, get_presence
from apps.common.cache import cache
from apps.common.db import atomic_core
from apps.common.outbox import write_outbox_event
from apps.identity.models import OrganisationMembership
from apps.notifications.models import NotificationInboxItem, NotificationRule
from apps.notifications.services.rules.text import redact, render_template
from apps.organisations.models import Organisation
from apps.routing.screen_pop import publish_workspace_frame
from apps.workforce.models import AgentProfile

logger = logging.getLogger(__name__)

DISPATCH_EVENT = "notification.dispatch_requested"
INBOX_TTL = timedelta(days=30)


async def route_notification(envelope: dict) -> int:
    """Write inbox rows for matching rules. Returns how many rows were written."""

    event_type = str(envelope.get("event_type") or "")
    if event_type == DISPATCH_EVENT:
        return 0

    organisation_id = envelope.get("organisation_id")
    if not organisation_id:
        return 0

    rules = NotificationRule.objects.filter(
        organisation_id=organisation_id,
        is_active=True,
    )
    written = 0
    async for rule in rules:
        if not _matches(rule.event_type, event_type):
            continue
        written += await _apply_rule(rule, envelope)

    return written


def _matches(pattern: str, event_type: str) -> bool:
    if pattern.endswith("*"):
        return event_type.startswith(pattern[:-1])
    return pattern == event_type


async def _apply_rule(rule: NotificationRule, envelope: dict) -> int:
    """Create notifications for one rule, at most once per debounce window.

    The window is claimed before sending and released if sending fails, so a retry
    is not mistaken for a repeat.
    """

    values = {
        "event_type": envelope.get("event_type") or "",
        "aggregate_id": envelope.get("aggregate_id") or "",
        "organisation_id": envelope.get("organisation_id") or "",
        **(envelope.get("payload") or {}),
    }

    rendered = render_template(rule.debounce_key or "{event_type}", values)[:180]
    window_key = f"notify:win:{rule.organisation_id}:{rendered}"
    window = max(int(rule.debounce_seconds or 1), 1)
    if not await cache.aadd(window_key, "1", timeout=window):
        logger.info(
            "notification debounce collapsed organisation=%s key=%s",
            rule.organisation_id,
            rendered,
        )
        return 0

    try:
        return await _fan_out(rule, envelope, values)
    except Exception:
        await cache.adelete(window_key)
        raise


@atomic_core
def _record_inbox_item(
    *,
    rule: NotificationRule,
    organisation: Organisation,
    user_id,
    title: str,
    body: str,
    payload: dict,
    cascade: bool,
    correlation_id,
) -> NotificationInboxItem:
    item = NotificationInboxItem.objects.create(
        organisation_id=rule.organisation_id,
        user_id=user_id,
        rule=rule,
        title=title,
        body=body,
        payload=payload,
        expires_at=timezone.now() + INBOX_TTL,
    )

    if cascade:
        logger.info(
            "notification cascade organisation=%s inbox=%s",
            rule.organisation_id,
            item.id,
        )
        write_outbox_event(
            organisation=organisation,
            aggregate_type="notification",
            aggregate_id=item.id,
            event_type=DISPATCH_EVENT,
            payload={
                "inbox_item_id": str(item.id),
                "channels": list(rule.channels or []),
            },
            correlation_id=correlation_id,
        )

    return item


async def _fan_out(rule: NotificationRule, envelope: dict, values: dict) -> int:
    memberships = await _recipients(rule, rule.organisation_id)
    if not memberships:
        return 0

    title = str(render_template(rule.title_template, values))[:255]
    body = str(render_template(rule.body_template, values))
    title = str(redact(title))
    body = str(redact(body))
    payload = redact(envelope.get("payload") or {})
    organisation = await Organisation.objects.aget(pk=rule.organisation_id)
    written = 0
    cascade = _should_cascade(rule)
    for membership in memberships:
        online = await _user_is_online(
            organisation_id=rule.organisation_id,
            user_id=membership.user_id,
        )
        item = await _record_inbox_item(
            rule=rule,
            organisation=organisation,
            user_id=membership.user_id,
            title=title,
            body=body,
            payload=payload if isinstance(payload, dict) else {},
            cascade=cascade and not online,
            correlation_id=_correlation(envelope),
        )

        written += 1

        if online:
            await publish_workspace_frame(
                organisation_id=rule.organisation_id,
                frame="notification.toast",
                payload={
                    "inbox_id": str(item.id),
                    "title": title,
                    "body": body,
                },
                user_id=membership.user_id,
            )

    return written


def _should_cascade(rule: NotificationRule) -> bool:
    urgent = rule.severity == NotificationRule.Severity.URGENT
    return bool(rule.cascade_if_offline) or urgent


async def _user_is_online(*, organisation_id, user_id) -> bool:
    open_session = await WorkspaceClientSession.objects.filter(
        organisation_id=organisation_id,
        user_id=user_id,
        disconnected_at__isnull=True,
    ).aexists()
    if not open_session:
        return False

    agent = await AgentProfile.objects.filter(
        organisation_id=organisation_id,
        membership__user_id=user_id,
    ).afirst()
    if agent is None:
        return True

    status = await get_presence(organisation_id=organisation_id, agent_id=agent.id)
    return status is not PresenceStatus.OFFLINE


async def _recipients(rule: NotificationRule, organisation_id):
    spec = rule.recipient or {}
    kind = spec.get("kind")
    rows = OrganisationMembership.objects.filter(
        organisation_id=organisation_id,
        status=OrganisationMembership.Status.ACTIVE,
    )

    if kind == "user":
        rows = rows.filter(user_id=spec.get("user_id"))
    elif kind == "role":
        rows = rows.filter(role=spec.get("role"))
    elif kind != "broadcast":
        return []

    return [row async for row in rows]


def _correlation(envelope: dict):
    raw = envelope.get("correlation_id")
    if not raw:
        return None

    try:
        return uuid.UUID(str(raw))
    except ValueError:
        return None

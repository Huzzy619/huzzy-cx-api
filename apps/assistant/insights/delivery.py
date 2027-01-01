"""Send a ready digest to its audience (ASK-DI-35, 36).

Reports always shows it. Each recipient gets only the cards their role may
see; someone who may see none gets nothing. Inbox, email and push follow
the settings' ``delivery`` by role, and each person's own mutes.
"""

import logging

from django.utils import timezone

from apps.assistant.insights import pipeline
from apps.assistant.models import DailyInsight, InsightConfig, InsightItem
from apps.assistant.repositories.insights import (
    daily_insight_repository,
    insight_config_repository,
)
from apps.assistant.services.personal.inbox import send_to_inbox
from apps.common.permissions import permissions_for_role
from apps.notifications.messaging.context import frontend_url
from apps.notifications.services.delivery.providers import send_email
from apps.routing.screen_pop import publish_workspace_frame

logger = logging.getLogger(__name__)

READY_EVENT = "assistant.insight.ready"
# Who sees the digest when the settings don't say (ASK-INS-35).
DEFAULT_AUDIENCE = ["owner", "admin", "supervisor", "qa", "finance"]
# Channels by default: the bell and the phone, no email.
DEFAULT_DELIVERY = {"inbox": DEFAULT_AUDIENCE, "push": DEFAULT_AUDIENCE, "email": []}


def audience(config: InsightConfig) -> list[str]:
    return list(config.audience_roles or DEFAULT_AUDIENCE)


def channel_roles(config: InsightConfig, channel: str) -> list[str]:
    delivery = config.delivery or {}
    return list(delivery.get(channel, DEFAULT_DELIVERY[channel]))


def visible(items: list[InsightItem], permissions) -> list[InsightItem]:
    """The cards someone holding ``permissions`` may see (ASK-DI-20)."""

    return [i for i in items if set(i.required_permissions) <= set(permissions)]


async def deliver(digest: DailyInsight) -> int:
    """Send the digest once. Returns how many people got it."""

    if digest.preview or digest.status != DailyInsight.Status.READY:
        return 0
    if digest.delivered_at is not None:
        return 0

    config = await insight_config_repository.for_organisation(digest.organisation_id)
    items = await daily_insight_repository.items(digest)

    # The Reports band refreshes for everyone online.
    await publish_workspace_frame(
        organisation_id=digest.organisation_id,
        frame=READY_EVENT,
        payload={"date": digest.date.isoformat()},
    )

    sent = 0
    recipients = await daily_insight_repository.recipients(
        organisation_id=digest.organisation_id, roles=audience(config)
    )
    for user, role in recipients:
        mine = visible(items, permissions_for_role(role))
        if not mine:
            continue

        try:
            await _send(digest, config, user, role, mine)
            sent += 1
        except Exception:
            logger.warning("Insight delivery failed", exc_info=True)

    await daily_insight_repository.finish(digest, delivered_at=timezone.now())
    return sent


def _count(items: list[InsightItem]) -> str:
    return f"{len(items)} card{'s' if len(items) != 1 else ''}"


async def _send(digest, config, user, role, items) -> None:
    label = f"{digest.date:%a %d %b}"
    title = "Today's insights are ready"
    # No figures here: this can reach a lock screen (ASK-INS-36).
    body = f"{_count(items)} from {label}. Open Reports to see them."

    if role in channel_roles(config, "inbox") or role in channel_roles(config, "push"):
        await send_to_inbox(
            organisation_id=digest.organisation_id,
            user_id=user.id,
            title=title,
            body=body,
            payload={
                "event_type": READY_EVENT,
                "insight_id": str(digest.id),
                "date": digest.date.isoformat(),
            },
            push=role in channel_roles(config, "push"),
        )

    if role in channel_roles(config, "email") and user.email:
        if await daily_insight_repository.email_muted(
            organisation_id=digest.organisation_id, user_id=user.id
        ):
            return

        lines = "\n".join(f"• {item.headline}" for item in items)
        await send_email(
            to=user.email,
            subject=f"Kora insights for {label}",
            body=(
                f"{pipeline.headline(digest.date, items)}\n\n{lines}\n\n"
                f"See the details: {frontend_url('/app/reports')}"
            ),
        )

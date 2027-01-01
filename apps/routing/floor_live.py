"""The live supervisor floor (M09, MOB-BE-23).

Frames go to the floor group, which only roles that may read the floor join:

- ``queue.metrics``: KPIs, queues and live conversations. Any change to an offer
  or a conversation asks for one; they are coalesced so an organisation gets at
  most one every ``COALESCE_SECONDS``, computed when it is sent (never stale).
- ``agent.presence``: one agent's presence and open conversations, on change.

And one alert: a queue whose oldest wait passes its target sends its supervisors
a time-sensitive notification, once per breach.
"""

from __future__ import annotations

import logging
from datetime import timedelta

from django.db import transaction
from django.db.models import Min
from django.utils import timezone

from apps.common.cache import cache
from apps.common.permissions import Permission, permissions_for_role
from apps.common.ws.publish import apublish

logger = logging.getLogger(__name__)

COALESCE_SECONDS = 2
# After an alert, the same queue stays quiet this long even if it is still breached.
SLA_ALERT_COOLDOWN_SECONDS = 10 * 60


def floor_group(organisation_id) -> str:
    return f"org.{organisation_id}.floor"


def can_watch_floor(role: str | None) -> bool:
    return Permission.FLOOR_READ in permissions_for_role(role)


# --- queue.metrics ------------------------------------------------------------------


def floor_changed(organisation_id) -> None:
    """Something on the floor changed. Called from model signals (sync code).

    Only committed changes count, and only the first change in a window schedules
    a send; the send reads the floor fresh, so later changes are included.
    The cached floor snapshot is dropped on every change, so a poll that
    follows is fresh too.
    """

    from apps.routing.cache import floor_cache

    floor_cache.invalidate(scope_id=organisation_id)

    def schedule() -> None:
        if not cache.add(f"floor:pending:{organisation_id}", 1, COALESCE_SECONDS):
            return

        from workers.interaction_tasks import publish_floor_metrics

        publish_floor_metrics.apply_async(
            args=[str(organisation_id)], countdown=COALESCE_SECONDS
        )

    transaction.on_commit(schedule)


async def publish_metrics(organisation_id) -> None:
    from apps.routing.services.floor import floor_metrics

    metrics = await floor_metrics(organisation_id=organisation_id)
    await apublish(floor_group(organisation_id), "queue.metrics", metrics)


# --- agent.presence -----------------------------------------------------------------


async def publish_presence(*, organisation_id, agent_id) -> None:
    from apps.routing.services.floor import person_row
    from apps.workforce.models import AgentProfile

    agent = await (
        AgentProfile.objects.filter(pk=agent_id, organisation_id=organisation_id)
        .select_related("membership__user")
        .afirst()
    )
    if agent is None:
        return

    row = await person_row(organisation_id=organisation_id, agent=agent)
    await apublish(floor_group(organisation_id), "agent.presence", row)


# --- SLA breach alerts --------------------------------------------------------------


async def alert_sla_breaches() -> int:
    """Alert supervisors about queues whose oldest wait is past target. Run by beat."""

    from apps.contact_centres.models import Queue
    from apps.interactions.models import InteractionAssignment

    now = timezone.now()

    waiting = (
        InteractionAssignment.objects.filter(
            status=InteractionAssignment.Status.OFFERED, queue__isnull=False
        )
        .values("queue_id")
        .annotate(oldest=Min("created_at"))
    )

    alerted = 0
    async for row in waiting:
        queue = await Queue.objects.filter(pk=row["queue_id"], is_active=True).afirst()
        if queue is None or not queue.max_wait_seconds:
            continue

        wait = now - row["oldest"]
        if wait <= timedelta(seconds=queue.max_wait_seconds):
            continue
        if not cache.add(f"floor:sla:{queue.id}", 1, SLA_ALERT_COOLDOWN_SECONDS):
            continue

        await _alert_supervisors(queue, wait_seconds=int(wait.total_seconds()))
        alerted += 1

    return alerted


async def _alert_supervisors(queue, *, wait_seconds: int) -> None:
    from apps.notifications.models import NotificationInboxItem
    from apps.notifications.services.delivery.dispatch import deliver_notification

    minutes = max(1, wait_seconds // 60)
    for user_id in await _supervisors_of(queue):
        item = await NotificationInboxItem.objects.acreate(
            organisation_id=queue.organisation_id,
            user_id=user_id,
            title=f"{queue.name} is past its wait target",
            body=f"A customer has waited {minutes} min. Open the floor to help.",
            payload={"event_type": "queue.sla_breached", "queue_id": str(queue.id)},
            expires_at=timezone.now() + timedelta(hours=1),
        )
        try:
            await deliver_notification(
                inbox_item_id=item.id, organisation_id=queue.organisation_id
            )
        except Exception:  # noqa: BLE001 - one phone failing never blocks the rest
            logger.warning("SLA alert push failed for queue %s", queue.id)

    logger.info("sla breach alert queue=%s wait_seconds=%s", queue.id, wait_seconds)


async def _supervisors_of(queue) -> list:
    """Active supervisors whose scope includes the queue. A supervisor with no
    queue memberships oversees the whole workspace (as for interventions)."""

    from apps.agents.models import AgentQueueMembership
    from apps.identity.models import OrganisationMembership

    users = []
    async for user_id in OrganisationMembership.objects.filter(
        organisation_id=queue.organisation_id,
        role=OrganisationMembership.Role.SUPERVISOR,
        status=OrganisationMembership.Status.ACTIVE,
    ).values_list("user_id", flat=True):
        queues = [
            queue_id
            async for queue_id in AgentQueueMembership.objects.filter(
                organisation_id=queue.organisation_id,
                agent__membership__user_id=user_id,
                archived_at__isnull=True,
            ).values_list("queue_id", flat=True)
        ]
        if not queues or queue.id in queues:
            users.append(user_id)

    return users

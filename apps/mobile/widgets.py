"""Home-screen widget summaries (M12, MOB-BE-53).

Three small, aggregate-only answers, each under 1 KB:

- ``queue``: one queue's waiting, longest wait and service level (supervisors).
- ``fleet``: today's AI resolution, escalations, conversations and credits (owners).
- ``day``: the signed-in agent's presence and conversations handled today.

No customer names, numbers or messages ever appear here: widgets are on the
home and lock screens.
"""

from __future__ import annotations

from django.utils import timezone

from apps.agents.presence import get_active_interactions, get_presence
from apps.common.exceptions import NotFoundError, PermissionDeniedError
from apps.common.permissions import Permission
from apps.common.security import SecurityContext
from apps.contact_centres.models import Queue
from apps.interactions.analytics import metrics
from apps.interactions.models import InteractionAssignment
from apps.mobile.home import credits, window
from apps.organisations.models import Organisation
from apps.routing.services.floor import HANDLED, is_breaching, queue_row
from apps.workforce.models import AgentProfile

KINDS = ("queue", "fleet", "day")
NEEDS = {
    "queue": Permission.FLOOR_READ,
    "fleet": Permission.ANALYTICS_READ,
    "day": Permission.INTERACTIONS_ACTION,
}


def _allowed(auth: SecurityContext, kind: str) -> None:
    if not auth.has_permission(NEEDS[kind]):
        raise PermissionDeniedError(f"This widget needs {NEEDS[kind]}.")


async def _queue_for(organisation_id, queue_id) -> Queue:
    """The queue asked for, or else the one with the most customers waiting."""

    queues = Queue.objects.filter(organisation_id=organisation_id, is_active=True)

    if queue_id:
        queue = await queues.filter(pk=queue_id).afirst()
        if queue is None:
            raise NotFoundError("Queue not found.")

        return queue

    busiest = None
    async for queue in queues.order_by("name"):
        waiting = await InteractionAssignment.objects.filter(
            queue=queue, status=InteractionAssignment.Status.OFFERED
        ).acount()
        if busiest is None or waiting > busiest[0]:
            busiest = (waiting, queue)

    if busiest is None:
        raise NotFoundError("This workspace has no queues.")

    return busiest[1]


async def queue_widget(auth: SecurityContext, queue_id=None) -> dict:
    queue = await _queue_for(auth.organisation_id, queue_id)
    row = await queue_row(queue)
    return {
        "queue_id": row["id"],
        "queue_name": row["name"],
        "waiting": row["waiting"],
        "oldest_wait_seconds": row["oldest_wait_seconds"],
        "target_wait_seconds": row["target_wait_seconds"],
        "service_level": row["service_level"],
        "breaching": is_breaching(row),
    }


async def fleet_widget(auth: SecurityContext) -> dict:
    org = await Organisation.objects.aget(id=auth.organisation_id)
    today = window("today", org.timezone)
    summary = await metrics.summary(org.id, today.start, today.end)
    wallet = (
        await credits(org.id) if auth.has_permission(Permission.BILLING_READ) else None
    )

    return {
        "conversations": summary["conversations"],
        "ai_resolved_rate": summary["ai_resolved_rate"],
        "escalated_rate": summary["escalated_rate"],
        "credits_balance": wallet["balance"] if wallet else None,
        "credits_low": wallet["low"] if wallet else None,
    }


async def day_widget(auth: SecurityContext) -> dict:
    agent = await AgentProfile.objects.filter(
        organisation_id=auth.organisation_id,
        membership__user_id=auth.user_id,
        status=AgentProfile.Status.ACTIVE,
    ).afirst()
    if agent is None:
        raise NotFoundError("No agent profile for this person.")

    org = await Organisation.objects.aget(id=auth.organisation_id)
    today = window("today", org.timezone)
    handled = await InteractionAssignment.objects.filter(
        agent=agent, status__in=HANDLED, assigned_at__gte=today.start
    ).acount()

    return {
        "presence": str(await get_presence(organisation_id=org.id, agent_id=agent.id)),
        "handled_today": handled,
        "open_now": await get_active_interactions(
            organisation_id=org.id, agent_id=agent.id
        ),
    }


async def summary(auth: SecurityContext, kind: str, queue_id=None) -> dict:
    _allowed(auth, kind)
    body = {"kind": kind, "generated_at": timezone.now()}

    if kind == "queue":
        body["queue"] = await queue_widget(auth, queue_id)
    elif kind == "fleet":
        body["fleet"] = await fleet_widget(auth)
    else:
        body["day"] = await day_widget(auth)

    return body

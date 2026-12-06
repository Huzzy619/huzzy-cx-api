"""The supervisor floor snapshot (S19: SPACE-40–43)."""

from datetime import timedelta

from django.db.models import Min
from django.utils import timezone

from apps.agents.presence import get_active_interactions, get_presence
from apps.contact_centres.models import Queue
from apps.interactions.models import Interaction, InteractionAssignment
from apps.workforce.models import AgentProfile

LIVE_STATUSES = (
    Interaction.Status.ROUTING,
    Interaction.Status.RINGING,
    Interaction.Status.IN_PROGRESS,
    Interaction.Status.ACTIVE,
    Interaction.Status.ON_HOLD,
    Interaction.Status.TRANSFERRING,
    Interaction.Status.QUEUED,
)
HANDLED = (InteractionAssignment.Status.ACCEPTED, InteractionAssignment.Status.ENDED)


def _start_of_day():
    now = timezone.localtime()
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


async def _queue_row(queue: Queue, now, day_start) -> dict:
    offered = InteractionAssignment.objects.filter(
        queue=queue, status=InteractionAssignment.Status.OFFERED
    )
    waiting = await offered.acount()
    oldest = (await offered.aaggregate(first=Min("created_at")))["first"]
    decided = InteractionAssignment.objects.filter(
        queue=queue, created_at__gte=day_start
    ).exclude(status=InteractionAssignment.Status.OFFERED)
    total = await decided.acount()
    within = 0
    target = timedelta(seconds=queue.max_wait_seconds)
    async for row in decided.filter(status__in=HANDLED, assigned_at__isnull=False):
        if row.assigned_at and row.assigned_at - row.created_at <= target:
            within += 1
    abandoned = await Interaction.objects.filter(
        queue=queue,
        status=Interaction.Status.ABANDONED,
        ended_at__gte=day_start,
    ).acount()
    return {
        "id": str(queue.id),
        "name": queue.name,
        "waiting": waiting,
        "oldest_wait_seconds": int((now - oldest).total_seconds()) if oldest else None,
        "target_wait_seconds": queue.max_wait_seconds,
        # Share of today's decided offers answered within the queue's target (INS-56).
        "service_level": round(within * 100 / total) if total else None,
        "abandoned_today": abandoned,
    }


async def queue_row(queue: Queue) -> dict:
    """One queue's live figures, as on the floor (widgets and Live Activities, M12)."""

    return await _queue_row(queue, timezone.now(), _start_of_day())


def is_breaching(row: dict) -> bool:
    """The oldest waiting customer is past the queue's target wait."""

    oldest = row.get("oldest_wait_seconds")
    target = row.get("target_wait_seconds")
    return bool(target) and oldest is not None and oldest > target


async def person_row(*, organisation_id, agent: AgentProfile) -> dict:
    user = agent.membership.user
    return {
        "agent_id": str(agent.id),
        "name": user.full_name or user.email,
        "presence": str(
            await get_presence(organisation_id=organisation_id, agent_id=agent.id)
        ),
        "active_interactions": await get_active_interactions(
            organisation_id=organisation_id, agent_id=agent.id
        ),
    }


async def floor_people(*, organisation_id) -> list[dict]:
    return [
        await person_row(organisation_id=organisation_id, agent=agent)
        async for agent in AgentProfile.objects.filter(
            organisation_id=organisation_id, status=AgentProfile.Status.ACTIVE
        ).select_related("membership__user")
    ]


def _agent_name(assignment: InteractionAssignment | None) -> str | None:
    if assignment is None or assignment.agent is None:
        return None
    user = assignment.agent.membership.user
    return user.full_name or user.email


async def _live_row(row: Interaction) -> dict:
    person = await (
        InteractionAssignment.objects.filter(interaction=row, status__in=HANDLED)
        .select_related("agent__membership__user")
        .order_by("-created_at")
        .afirst()
    )
    waiting = (
        not person
        and await InteractionAssignment.objects.filter(
            interaction=row, status=InteractionAssignment.Status.OFFERED
        ).aexists()
    )
    return {
        "interaction_id": str(row.id),
        "customer": row.customer.display_name if row.customer else row.customer_ref,
        "queue": row.queue.name if row.queue else None,
        "channel": row.channel,
        "status": row.status,
        "started_at": row.started_at.isoformat() if row.started_at else None,
        # person · waiting (offered, not yet taken) · ai
        "handled_by": "person" if person else ("waiting" if waiting else "ai"),
        "agent_name": _agent_name(person),
        "is_simulation": bool(row.is_simulation),
    }


def _kpis(queues: list[dict], live: list[dict]) -> dict:
    oldest = [
        q["oldest_wait_seconds"] for q in queues if q["oldest_wait_seconds"] is not None
    ]
    levels = [q["service_level"] for q in queues if q["service_level"] is not None]
    return {
        "waiting": sum(q["waiting"] for q in queues),
        "oldest_wait_seconds": max(oldest) if oldest else None,
        "service_level": round(sum(levels) / len(levels)) if levels else None,
        "abandoned_today": sum(q["abandoned_today"] for q in queues),
        "ai_live": sum(1 for row in live if row["handled_by"] == "ai"),
        "people_live": sum(1 for row in live if row["handled_by"] == "person"),
    }


async def floor_metrics(*, organisation_id) -> dict:
    """KPIs, queues and live conversations: everything on the floor but people.
    Also the payload of the live ``queue.metrics`` frame (M09)."""

    now = timezone.now()
    day_start = _start_of_day()
    queues = [
        await _queue_row(queue, now, day_start)
        async for queue in Queue.objects.filter(
            organisation_id=organisation_id, is_active=True
        ).order_by("name")
    ]
    live = [
        await _live_row(row)
        async for row in Interaction.objects.filter(
            organisation_id=organisation_id, status__in=LIVE_STATUSES
        )
        .select_related("customer", "queue")
        .order_by("-created_at")[:50]
    ]
    return {
        "kpis": _kpis(queues, live),
        "queues": queues,
        "live": live,
        "generated_at": now.isoformat(),
    }


async def floor_snapshot(*, organisation_id) -> dict:
    from apps.routing.cache import floor_cache

    async def build() -> dict:
        metrics = await floor_metrics(organisation_id=organisation_id)
        people = await floor_people(organisation_id=organisation_id)
        return {**metrics, "people": people}

    return await floor_cache.aget_or_build(build, scope_id=organisation_id)

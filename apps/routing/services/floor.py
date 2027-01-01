"""The supervisor floor snapshot (S19: SPACE-40–43)."""

from datetime import timedelta

from django.db.models import Count, DurationField, ExpressionWrapper, F, Min, Q, Value
from django.utils import timezone

from apps.agents.presence import get_presence_records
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


async def _queue_rows(queues: list[Queue], now, day_start) -> list[dict]:
    """Every queue's figures in two queries, however many queues there are."""

    is_offered = Q(status=InteractionAssignment.Status.OFFERED)
    is_decided = Q(created_at__gte=day_start) & ~is_offered
    target = ExpressionWrapper(
        F("queue__max_wait_seconds") * Value(timedelta(seconds=1)),
        output_field=DurationField(),
    )
    in_time = Q(status__in=HANDLED, assigned_at__lte=F("created_at") + target)
    offers = {
        row["queue_id"]: row
        async for row in InteractionAssignment.objects.filter(
            is_offered | is_decided, queue__in=queues
        )
        .order_by()
        .values("queue_id")
        .annotate(
            waiting=Count("pk", filter=is_offered),
            oldest=Min("created_at", filter=is_offered),
            decided=Count("pk", filter=is_decided),
            within=Count("pk", filter=is_decided & in_time),
        )
    }

    abandoned = {
        queue_id: count
        async for queue_id, count in Interaction.objects.filter(
            # The index on conversations starts with the workspace.
            organisation__in={queue.organisation_id for queue in queues},
            queue__in=queues,
            status=Interaction.Status.ABANDONED,
            ended_at__gte=day_start,
        )
        .order_by()
        .values_list("queue_id")
        .annotate(Count("pk"))
    }

    return [
        _queue_row(queue, offers.get(queue.id), abandoned.get(queue.id, 0), now)
        for queue in queues
    ]


def _queue_row(queue: Queue, offers: dict | None, abandoned: int, now) -> dict:
    offers = offers or {"waiting": 0, "oldest": None, "decided": 0, "within": 0}
    oldest, decided = offers["oldest"], offers["decided"]
    return {
        "id": str(queue.id),
        "name": queue.name,
        "waiting": offers["waiting"],
        "oldest_wait_seconds": int((now - oldest).total_seconds()) if oldest else None,
        "target_wait_seconds": queue.max_wait_seconds,
        # Share of today's decided offers answered within the queue's target (INS-56).
        "service_level": round(offers["within"] * 100 / decided) if decided else None,
        "abandoned_today": abandoned,
    }


async def queue_row(queue: Queue) -> dict:
    """One queue's live figures, as on the floor (widgets and Live Activities, M12)."""

    (row,) = await _queue_rows([queue], timezone.now(), _start_of_day())
    return row


def is_breaching(row: dict) -> bool:
    """The oldest waiting customer is past the queue's target wait."""

    oldest = row.get("oldest_wait_seconds")
    target = row.get("target_wait_seconds")
    return bool(target) and oldest is not None and oldest > target


async def person_row(*, organisation_id, agent: AgentProfile) -> dict:
    (row,) = await _person_rows(organisation_id, [agent])
    return row


async def _person_rows(organisation_id, agents: list[AgentProfile]) -> list[dict]:
    records = await get_presence_records(
        organisation_id=organisation_id, agent_ids=[agent.id for agent in agents]
    )
    return [
        {
            "agent_id": str(agent.id),
            "name": agent.membership.user.full_name or agent.membership.user.email,
            "presence": str(records[agent.id].status),
            "active_interactions": records[agent.id].active_interactions,
        }
        for agent in agents
    ]


async def floor_people(*, organisation_id) -> list[dict]:
    agents = [
        agent
        async for agent in AgentProfile.objects.filter(
            organisation_id=organisation_id, status=AgentProfile.Status.ACTIVE
        ).select_related("membership__user")
    ]
    return await _person_rows(organisation_id, agents)


def _agent_name(assignment: InteractionAssignment | None) -> str | None:
    if assignment is None or assignment.agent is None:
        return None

    user = assignment.agent.membership.user
    return user.full_name or user.email


async def live_row(row: Interaction) -> dict:
    (live,) = await _live_rows([row])
    return live


async def _live_rows(rows: list[Interaction]) -> list[dict]:
    """Live conversations with who has each one, in one query for all of them."""

    people: dict = {}
    waiting = set()
    # Oldest first, so the latest person to take a conversation is the one kept.
    async for assignment in (
        InteractionAssignment.objects.filter(
            interaction__in=rows,
            status__in=[*HANDLED, InteractionAssignment.Status.OFFERED],
        )
        .select_related("agent__membership__user")
        .order_by("created_at")
    ):
        if assignment.status == InteractionAssignment.Status.OFFERED:
            waiting.add(assignment.interaction_id)
        else:
            people[assignment.interaction_id] = assignment

    return [_live_row(row, people.get(row.id), row.id in waiting) for row in rows]


def _live_row(
    row: Interaction, person: InteractionAssignment | None, waiting: bool
) -> dict:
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
    """Floor totals from the queue rows. Averages skip queues with no data."""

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

    active = [
        queue
        async for queue in Queue.objects.filter(
            organisation_id=organisation_id, is_active=True
        ).order_by("name")
    ]

    queues = await _queue_rows(active, now, day_start)

    latest = [
        row
        async for row in Interaction.objects.filter(
            organisation_id=organisation_id, status__in=LIVE_STATUSES
        )
        .select_related("customer", "queue")
        .order_by("-created_at")[:50]
    ]

    live = await _live_rows(latest)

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

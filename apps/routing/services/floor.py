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
        if row.assigned_at - row.created_at <= target:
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


async def floor_snapshot(*, organisation_id) -> dict:
    now = timezone.now()
    day_start = _start_of_day()
    queues = [
        await _queue_row(queue, now, day_start)
        async for queue in Queue.objects.filter(
            organisation_id=organisation_id, is_active=True
        ).order_by("name")
    ]

    people = []
    async for agent in AgentProfile.objects.filter(
        organisation_id=organisation_id, status=AgentProfile.Status.ACTIVE
    ).select_related("membership__user"):
        user = agent.membership.user
        people.append(
            {
                "agent_id": str(agent.id),
                "name": user.full_name or user.email,
                "presence": str(
                    await get_presence(
                        organisation_id=organisation_id, agent_id=agent.id
                    )
                ),
                "active_interactions": await get_active_interactions(
                    organisation_id=organisation_id, agent_id=agent.id
                ),
            }
        )

    live = []
    async for row in (
        Interaction.objects.filter(
            organisation_id=organisation_id, status__in=LIVE_STATUSES
        )
        .select_related("customer", "queue")
        .order_by("-created_at")[:50]
    ):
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
        live.append(
            {
                "interaction_id": str(row.id),
                "customer": row.customer.display_name
                if row.customer
                else row.customer_ref,
                "queue": row.queue.name if row.queue else None,
                "channel": row.channel,
                "status": row.status,
                "started_at": row.started_at.isoformat() if row.started_at else None,
                # person · waiting (offered, not yet taken) · ai
                "handled_by": "person" if person else ("waiting" if waiting else "ai"),
                "agent_name": (
                    person.agent.membership.user.full_name
                    or person.agent.membership.user.email
                )
                if person
                else None,
                "is_simulation": bool(row.is_simulation),
            }
        )

    oldest = [
        q["oldest_wait_seconds"] for q in queues if q["oldest_wait_seconds"] is not None
    ]
    levels = [q["service_level"] for q in queues if q["service_level"] is not None]
    return {
        "kpis": {
            "waiting": sum(q["waiting"] for q in queues),
            "oldest_wait_seconds": max(oldest) if oldest else None,
            "service_level": round(sum(levels) / len(levels)) if levels else None,
            "abandoned_today": sum(q["abandoned_today"] for q in queues),
            "ai_live": sum(1 for row in live if row["handled_by"] == "ai"),
            "people_live": sum(1 for row in live if row["handled_by"] == "person"),
        },
        "queues": queues,
        "people": people,
        "live": live,
        "generated_at": now.isoformat(),
    }

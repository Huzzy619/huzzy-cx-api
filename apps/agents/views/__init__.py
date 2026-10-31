"""Escalation agent workspace API.

Exposes the escalation agent's real-time presence (read, set, heartbeat).
Routine contacts are handled by specialized AI agents; this surface is for
human takeover / oversight. Durable profile is PostgreSQL; presence is the
expiring lease in the cache.
"""

from __future__ import annotations

from django.conf import settings
from ninja import Router
from ninja.errors import HttpError

from apps.agents.presence import (
    PresenceStatus,
    get_active_interactions,
    get_presence,
    set_presence,
    touch_presence,
)
from apps.agents.schemas import PresenceRead, PresenceStatusInput
from apps.common.security import UniversalAuthBearer
from apps.workforce.models import AgentProfile

router = Router(tags=["agents"], auth=UniversalAuthBearer())


def _resolve_agent(request) -> AgentProfile:
    principal = request.auth
    if principal.role not in {"agent", "supervisor"}:
        raise HttpError(403, "No agent profile for this user.")
    agent = (
        AgentProfile.objects.filter(
            organisation_id=principal.organisation_id,
            membership__user_id=principal.user_id,
        ).first()
    )
    if agent is None:
        raise HttpError(403, "No agent profile for this user.")
    return agent


def _presence_read(agent: AgentProfile) -> dict:
    status = get_presence(organisation_id=agent.organisation_id, agent_id=agent.id)
    active = get_active_interactions(
        organisation_id=agent.organisation_id, agent_id=agent.id
    )
    return {
        "status": status.value,
        "active_interactions": active,
        "within_capacity": active < max(agent.max_concurrent_voice_calls, 1),
        "ttl_seconds": settings.AGENT_PRESENCE_TTL_SECONDS,
    }


@router.get("/presence", response=PresenceRead)
def get_agent_presence(request):
    return _presence_read(_resolve_agent(request))


@router.put("/presence", response=PresenceRead)
def put_agent_presence(request, payload: PresenceStatusInput):
    agent = _resolve_agent(request)
    from apps.agents.presence import effective_status

    try:
        requested = PresenceStatus(payload.status)
    except ValueError:
        raise HttpError(422, "Invalid presence status.") from None
    effective = effective_status(
        requested=requested,
        agent_enabled=agent.is_active,
    )
    set_presence(
        organisation_id=agent.organisation_id,
        agent_id=agent.id,
        status=effective,
        ttl_seconds=payload.ttl_seconds,
    )
    _broadcast_presence(agent, effective)
    return _presence_read(agent)


@router.post("/presence/heartbeat", response=PresenceRead)
def post_presence_heartbeat(request):
    agent = _resolve_agent(request)
    touch_presence(organisation_id=agent.organisation_id, agent_id=agent.id)
    return _presence_read(agent)


def _broadcast_presence(agent: AgentProfile, status: PresenceStatus) -> None:
    from apps.agents.broadcast import broadcast_agent_event

    broadcast_agent_event(
        organisation_id=agent.organisation_id,
        agent_id=agent.id,
        event_type="agent.presence_updated",
        payload={
            "status": status.value,
            "active_interactions": get_active_interactions(
                organisation_id=agent.organisation_id, agent_id=agent.id
            ),
        },
    )
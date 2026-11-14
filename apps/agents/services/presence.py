"""Escalation-agent presence."""

from __future__ import annotations

from typing import Any

from django.conf import settings
from ninja.errors import HttpError

from apps.agents.presence import (
    PresenceStatus,
    effective_status,
    get_active_interactions,
    get_presence,
    set_presence,
    touch_presence,
)
from apps.common.base_service import BaseService
from apps.workforce.models import AgentProfile
from apps.workforce.repositories import agent_profile_repository


async def resolve_agent(*, organisation_id, user_id, role: str | None) -> AgentProfile:
    if role not in {"agent", "supervisor"}:
        raise HttpError(403, "No agent profile for this user.")
    agent = await agent_profile_repository.afor_principal(
        organisation_id=organisation_id,
        user_id=user_id,
    )
    if agent is None:
        raise HttpError(403, "No agent profile for this user.")
    return agent


async def presence_read(agent: AgentProfile) -> dict:
    status = await get_presence(
        organisation_id=agent.organisation_id, agent_id=agent.id
    )
    active = await get_active_interactions(
        organisation_id=agent.organisation_id, agent_id=agent.id
    )
    return {
        "status": status.value,
        "active_interactions": active,
        "within_capacity": active < max(agent.max_concurrent_voice_calls, 1),
        "ttl_seconds": settings.AGENT_PRESENCE_TTL_SECONDS,
    }


async def read_presence(*, organisation_id, user_id, role) -> dict:
    return await presence_read(
        await resolve_agent(organisation_id=organisation_id, user_id=user_id, role=role)
    )


async def update_presence(
    *, organisation_id, user_id, role, status: str, ttl_seconds
) -> dict:
    agent = await resolve_agent(
        organisation_id=organisation_id, user_id=user_id, role=role
    )
    try:
        requested = PresenceStatus(status)
    except ValueError as exc:
        raise HttpError(422, "Invalid presence status.") from exc
    effective = effective_status(requested=requested, agent_enabled=agent.is_active)
    await set_presence(
        organisation_id=agent.organisation_id,
        agent_id=agent.id,
        status=effective,
        ttl_seconds=ttl_seconds,
    )
    from apps.agents.broadcast import broadcast_agent_event

    await broadcast_agent_event(
        organisation_id=agent.organisation_id,
        agent_id=agent.id,
        event_type="agent.presence_updated",
        payload={
            "status": effective.value,
            "active_interactions": await get_active_interactions(
                organisation_id=agent.organisation_id, agent_id=agent.id
            ),
        },
    )
    return await presence_read(agent)


async def heartbeat(*, organisation_id, user_id, role) -> dict:
    agent = await resolve_agent(
        organisation_id=organisation_id, user_id=user_id, role=role
    )
    await touch_presence(organisation_id=agent.organisation_id, agent_id=agent.id)
    return await presence_read(agent)


class _PrincipalService(BaseService):
    def __init__(self, *, organisation_id, user_id, role):
        self.organisation_id = organisation_id
        self.user_id = user_id
        self.role = role


class GetPresenceService(_PrincipalService):
    async def process(self, *args: Any, **kwargs: Any) -> dict:
        return await read_presence(
            organisation_id=self.organisation_id,
            user_id=self.user_id,
            role=self.role,
        )


class UpdatePresenceService(_PrincipalService):
    def __init__(self, *, status: str, ttl_seconds, **principal):
        super().__init__(**principal)
        self.status = status
        self.ttl_seconds = ttl_seconds

    async def process(self, *args: Any, **kwargs: Any) -> dict:
        return await update_presence(
            organisation_id=self.organisation_id,
            user_id=self.user_id,
            role=self.role,
            status=self.status,
            ttl_seconds=self.ttl_seconds,
        )


class HeartbeatPresenceService(_PrincipalService):
    async def process(self, *args: Any, **kwargs: Any) -> dict:
        return await heartbeat(
            organisation_id=self.organisation_id,
            user_id=self.user_id,
            role=self.role,
        )

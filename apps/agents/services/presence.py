"""Escalation-agent presence."""

from __future__ import annotations

from typing import Any

from asgiref.sync import sync_to_async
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


def resolve_agent(*, organisation_id, user_id, role: str | None) -> AgentProfile:
    if role not in {"agent", "supervisor"}:
        raise HttpError(403, "No agent profile for this user.")
    agent = agent_profile_repository.for_principal(
        organisation_id=organisation_id,
        user_id=user_id,
    )
    if agent is None:
        raise HttpError(403, "No agent profile for this user.")
    return agent


def presence_read(agent: AgentProfile) -> dict:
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


def read_presence(*, organisation_id, user_id, role) -> dict:
    return presence_read(
        resolve_agent(organisation_id=organisation_id, user_id=user_id, role=role)
    )


def update_presence(
    *, organisation_id, user_id, role, status: str, ttl_seconds
) -> dict:
    agent = resolve_agent(organisation_id=organisation_id, user_id=user_id, role=role)
    try:
        requested = PresenceStatus(status)
    except ValueError as exc:
        raise HttpError(422, "Invalid presence status.") from exc
    effective = effective_status(requested=requested, agent_enabled=agent.is_active)
    set_presence(
        organisation_id=agent.organisation_id,
        agent_id=agent.id,
        status=effective,
        ttl_seconds=ttl_seconds,
    )
    from apps.agents.broadcast import broadcast_agent_event

    broadcast_agent_event(
        organisation_id=agent.organisation_id,
        agent_id=agent.id,
        event_type="agent.presence_updated",
        payload={
            "status": effective.value,
            "active_interactions": get_active_interactions(
                organisation_id=agent.organisation_id, agent_id=agent.id
            ),
        },
    )
    return presence_read(agent)


def heartbeat(*, organisation_id, user_id, role) -> dict:
    agent = resolve_agent(organisation_id=organisation_id, user_id=user_id, role=role)
    touch_presence(organisation_id=agent.organisation_id, agent_id=agent.id)
    return presence_read(agent)


class _PrincipalService(BaseService):
    def __init__(self, *, organisation_id, user_id, role):
        self.organisation_id = organisation_id
        self.user_id = user_id
        self.role = role


class GetPresenceService(_PrincipalService):
    async def process(self, *args: Any, **kwargs: Any) -> dict:
        return await sync_to_async(read_presence)(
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
        return await sync_to_async(update_presence)(
            organisation_id=self.organisation_id,
            user_id=self.user_id,
            role=self.role,
            status=self.status,
            ttl_seconds=self.ttl_seconds,
        )


class HeartbeatPresenceService(_PrincipalService):
    async def process(self, *args: Any, **kwargs: Any) -> dict:
        return await sync_to_async(heartbeat)(
            organisation_id=self.organisation_id,
            user_id=self.user_id,
            role=self.role,
        )

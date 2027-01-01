"""Escalation-agent presence."""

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


async def presence_read(agent: AgentProfile, device_session_id=None) -> dict:
    from apps.agents.surfaces import live_surfaces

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
        # Where offers ring right now (MOB-BE-40): "this phone, Chrome on MacBook".
        "surfaces": [
            {
                "id": s.id,
                "kind": s.kind,
                "platform": s.platform,
                "name": s.name,
                "push": s.push,
                "current": bool(device_session_id) and s.id == str(device_session_id),
            }
            for s in (
                await live_surfaces(
                    organisation_id=agent.organisation_id, agent_id=agent.id
                )
                if status is not PresenceStatus.OFFLINE
                else []
            )
        ],
    }


class _PrincipalService(BaseService):
    def __init__(self, *, organisation_id, user_id, role, device_session_id=None):
        self.organisation_id = organisation_id
        self.user_id = user_id
        self.role = role
        self.device_session_id = device_session_id

    async def read(self, agent: AgentProfile) -> dict:
        return await presence_read(agent, self.device_session_id)

    async def record(self, agent: AgentProfile) -> None:
        from apps.agents.surfaces import record_surface

        await record_surface(
            organisation_id=agent.organisation_id,
            agent_id=agent.id,
            device_session_id=self.device_session_id,
        )

    async def agent(self) -> AgentProfile:
        return await resolve_agent(
            organisation_id=self.organisation_id,
            user_id=self.user_id,
            role=self.role,
        )


class GetPresenceService(_PrincipalService):
    async def process(self, *args: Any, **kwargs: Any) -> dict:
        return await self.read(await self.agent())


class UpdatePresenceService(_PrincipalService):
    def __init__(self, *, status: str, ttl_seconds, **principal):
        super().__init__(**principal)
        self.status = status
        self.ttl_seconds = ttl_seconds

    async def process(self, *args: Any, **kwargs: Any) -> dict:
        agent = await self.agent()

        try:
            requested = PresenceStatus(self.status)
        except ValueError as exc:
            raise HttpError(422, "Invalid presence status.") from exc

        effective = effective_status(requested=requested, agent_enabled=agent.is_active)
        if effective is not PresenceStatus.OFFLINE:
            await self.record(agent)

        await set_presence(
            organisation_id=agent.organisation_id,
            agent_id=agent.id,
            status=effective,
            ttl_seconds=self.ttl_seconds,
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

        return await self.read(agent)


class HeartbeatPresenceService(_PrincipalService):
    async def process(self, *args: Any, **kwargs: Any) -> dict:
        agent = await self.agent()
        if (
            await get_presence(organisation_id=agent.organisation_id, agent_id=agent.id)
            is not PresenceStatus.OFFLINE
        ):
            await self.record(agent)

        await touch_presence(organisation_id=agent.organisation_id, agent_id=agent.id)
        return await self.read(agent)


class OverridePresenceService(BaseService):
    """A supervisor sets another agent's presence (``presence:override``;
    Ask Kora's ``set_agent_presence``). Returns the status before and after."""

    def __init__(self, *, organisation_id, agent_id, status: str):
        self.organisation_id = organisation_id
        self.agent_id = agent_id
        self.status = status

    async def process(self, *args: Any, **kwargs: Any) -> dict:
        from apps.agents.broadcast import broadcast_agent_event

        agent = await agent_profile_repository.afilter_first(
            organisation_id=self.organisation_id, id=self.agent_id
        )
        if agent is None:
            raise HttpError(404, "Agent not found.")

        requested = PresenceStatus(self.status)
        before = await get_presence(
            organisation_id=agent.organisation_id, agent_id=agent.id
        )
        effective = effective_status(requested=requested, agent_enabled=agent.is_active)
        await set_presence(
            organisation_id=agent.organisation_id, agent_id=agent.id, status=effective
        )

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

        return {"before": before.value, "after": effective.value}

"""Real-time agent operations WebSocket consumers.

A browser connects with ``?token=<bearer token>``. The token is validated and
the consumer subscribes to the organisation's agent group so it receives
presence changes, handoff offers and assignment updates live.
"""

import logging
from urllib.parse import parse_qs

from channels.generic.websocket import AsyncJsonWebsocketConsumer

from apps.agents.presence import (
    PresenceStatus,
    effective_status,
    get_active_interactions,
    get_presence,
    set_presence,
    touch_presence,
)
from apps.common.exceptions import KoraError
from apps.common.security import SecurityContext, resolve_security_context_from_token
from apps.common.ws import ReleasesDbConnections
from apps.identity.tokens import TokenError
from apps.workforce.models import AgentProfile

logger = logging.getLogger(__name__)


class AgentOpsConsumer(ReleasesDbConnections, AsyncJsonWebsocketConsumer):
    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._principal: SecurityContext | None = None
        self._agent: AgentProfile | None = None
        self._org_group = ""
        self._agent_group = ""

    async def connect(self) -> None:
        token = self.token_from_query()
        if not token:
            await self.close(code=4001)
            return
        try:
            principal = await resolve_security_context_from_token(token=token)
        except (TokenError, KoraError) as exc:
            logger.info("Rejected agent websocket: %s", exc)
            await self.close(code=4001)
            return
        if principal.role not in {"agent", "supervisor"}:
            await self.close(code=4003)
            return
        self._principal = principal
        agent = await self._load_agent()
        if agent is None:
            await self.close(code=4003)
            return
        self._agent = agent

        self._org_group = f"org.{principal.organisation_id}.agents"
        self._agent_group = f"agent.{agent.id}"
        await self.channel_layer.group_add(self._org_group, self.channel_name)
        await self.channel_layer.group_add(self._agent_group, self.channel_name)
        await self.accept()
        await self.send_json(
            {
                "type": "agent.hello",
                "agent_id": str(agent.id),
                "organisation_id": str(principal.organisation_id),
                "status": (await self._current_presence()).value,
            }
        )

    async def disconnect(self, code) -> None:  # noqa: ARG002
        if self._org_group and self._agent_group:
            await self.channel_layer.group_discard(self._org_group, self.channel_name)
            await self.channel_layer.group_discard(self._agent_group, self.channel_name)

    def token_from_query(self) -> str | None:
        query = parse_qs(self.scope.get("query_string", b"").decode())
        values = query.get("token")
        return values[0] if values else None

    def _require_session(self) -> tuple[SecurityContext, AgentProfile]:
        principal = self._principal
        agent = self._agent
        if principal is None or agent is None:
            raise RuntimeError("Agent websocket is not connected.")
        return principal, agent

    async def _load_agent(self) -> AgentProfile | None:
        principal = self._principal
        if principal is None:
            return None
        return await AgentProfile.objects.filter(
            organisation_id=principal.organisation_id,
            membership__user_id=principal.user_id,
        ).afirst()

    async def _current_presence(self) -> PresenceStatus:
        principal, agent = self._require_session()
        return await get_presence(
            organisation_id=principal.organisation_id,
            agent_id=agent.id,
        )

    async def receive_json(self, content: dict, **kwargs) -> None:  # noqa: ARG002
        principal, agent = self._require_session()
        action = content.get("action")
        if action == "presence.heartbeat":
            await touch_presence(
                organisation_id=principal.organisation_id,
                agent_id=agent.id,
            )
            await self.send_json(
                {
                    "type": "agent.presence",
                    "status": (await self._current_presence()).value,
                    "active_interactions": await self._active_interactions(),
                }
            )
            return
        if action == "presence.set":
            status = content.get("status")
            try:
                requested = PresenceStatus(status)
            except ValueError:
                await self.send_json(
                    {"type": "agent.error", "message": "Invalid presence status."}
                )
                return
            effective = effective_status(
                requested=requested,
                agent_enabled=agent.is_active,
            )
            await set_presence(
                organisation_id=principal.organisation_id,
                agent_id=agent.id,
                status=effective,
            )
            await self._broadcast_presence(effective)
            await self.send_json(
                {
                    "type": "agent.presence",
                    "status": effective.value,
                    "active_interactions": await self._active_interactions(),
                }
            )
            return
        await self.send_json({"type": "agent.error", "message": "Unknown action."})

    async def _active_interactions(self) -> int:
        principal, agent = self._require_session()
        return await get_active_interactions(
            organisation_id=principal.organisation_id,
            agent_id=agent.id,
        )

    async def _broadcast_presence(self, status: PresenceStatus) -> None:
        from apps.agents.broadcast import broadcast_agent_event

        principal, agent = self._require_session()
        await broadcast_agent_event(
            organisation_id=principal.organisation_id,
            agent_id=agent.id,
            event_type="agent.presence_updated",
            payload={
                "status": status.value,
                "active_interactions": await self._active_interactions(),
            },
        )

    async def agent_event(self, event: dict) -> None:
        await self.send_json(
            {
                "type": event.get("event_type", "agent.event"),
                "agent_id": event.get("agent_id"),
                "payload": event.get("payload", {}),
            }
        )

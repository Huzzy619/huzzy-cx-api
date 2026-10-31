"""Real-time agent operations WebSocket consumers.

A browser connects with ``?token=<bearer token>``. The token is validated and
the consumer subscribes to the organisation's agent group so it receives
presence changes, handoff offers and assignment updates live.
"""

from __future__ import annotations

import logging
from urllib.parse import parse_qs

from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncJsonWebsocketConsumer

from apps.agents.presence import (
    PresenceStatus,
    effective_status,
    get_active_interactions,
    set_presence,
    touch_presence,
)
from apps.common.exceptions import KoraError
from apps.common.security import resolve_security_context_from_token
from apps.identity.tokens import TokenError
from apps.workforce.models import AgentProfile

logger = logging.getLogger(__name__)


class AgentOpsConsumer(AsyncJsonWebsocketConsumer):
    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._principal = None
        self._agent: AgentProfile | None = None
        self._org_group = ""
        self._agent_group = ""

    async def connect(self) -> None:
        token = self.token_from_query()
        if not token:
            await self.close(code=4001)
            return
        try:
            self._principal = await database_sync_to_async(
                resolve_security_context_from_token
            )(token=token)
        except (TokenError, KoraError) as exc:
            logger.info("Rejected agent websocket: %s", exc)
            await self.close(code=4001)
            return
        if self._principal.role not in {"agent", "supervisor"}:
            await self.close(code=4003)
            return
        self._agent = await self._load_agent()
        if self._agent is None:
            await self.close(code=4003)
            return

        self._org_group = f"org.{self._principal.organisation_id}.agents"
        self._agent_group = f"agent.{self._agent.id}"
        await self.channel_layer.group_add(self._org_group, self.channel_name)
        await self.channel_layer.group_add(self._agent_group, self.channel_name)
        await self.accept()
        await self.send_json(
            {
                "type": "agent.hello",
                "agent_id": str(self._agent.id),
                "organisation_id": str(self._principal.organisation_id),
                "status": (
                    self._current_presence().value
                    if self._current_presence()
                    else PresenceStatus.OFFLINE.value
                ),
            }
        )

    async def disconnect(self, close_code) -> None:  # noqa: ARG002
        if self._org_group and self._agent_group:
            await self.channel_layer.group_discard(self._org_group, self.channel_name)
            await self.channel_layer.group_discard(self._agent_group, self.channel_name)

    def token_from_query(self) -> str | None:
        query = parse_qs(self.scope.get("query_string", b"").decode())
        values = query.get("token")
        return values[0] if values else None

    @database_sync_to_async
    def _load_agent(self) -> AgentProfile | None:
        return (
            AgentProfile.objects.filter(
                organisation_id=self._principal.organisation_id,
                membership__user_id=self._principal.user_id,
            ).first()
        )

    def _current_presence(self) -> PresenceStatus:
        from apps.agents.presence import get_presence

        return get_presence(
            organisation_id=self._principal.organisation_id,
            agent_id=self._agent.id,
        )

    async def receive_json(self, content: dict, **kwargs) -> None:  # noqa: ARG002
        action = content.get("action")
        if action == "presence.heartbeat":
            await database_sync_to_async(touch_presence)(
                organisation_id=self._principal.organisation_id,
                agent_id=self._agent.id,
            )
            await self.send_json(
                {
                    "type": "agent.presence",
                    "status": self._current_presence().value,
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
                agent_enabled=self._agent.is_active,
            )
            set_presence(
                organisation_id=self._principal.organisation_id,
                agent_id=self._agent.id,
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
        return await database_sync_to_async(get_active_interactions)(
            organisation_id=self._principal.organisation_id,
            agent_id=self._agent.id,
        )

    async def _broadcast_presence(self, status: PresenceStatus) -> None:
        from apps.agents.broadcast import broadcast_agent_event

        await database_sync_to_async(broadcast_agent_event)(
            organisation_id=self._principal.organisation_id,
            agent_id=self._agent.id,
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
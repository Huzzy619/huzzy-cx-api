"""Real-time agent operations WebSocket consumer.

The client authenticates through ``SecureConsumer`` (first ``auth`` frame or an
``Authorization`` header; never the URL). Once in, the consumer subscribes to
the organisation's agent group so it receives presence changes, handoff offers
and assignment updates live.

Client frames: ``{"type": "presence.heartbeat"}`` and
``{"type": "presence.set", "payload": {"status": "<status>"}}``.
"""

from apps.agents.presence import (
    PresenceStatus,
    effective_status,
    get_active_interactions,
    get_presence,
    set_presence,
    touch_presence,
)
from apps.common.security import SecurityContext
from apps.common.ws import SecureConsumer
from apps.common.ws.schemas import ClientFrame
from apps.workforce.models import AgentProfile


class AgentOpsConsumer(SecureConsumer):
    ALLOWED_ROLES = frozenset({"agent", "supervisor"})

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._agent: AgentProfile | None = None

    async def authorise(self, principal: SecurityContext) -> bool:
        self._agent = await AgentProfile.objects.filter(
            organisation_id=principal.organisation_id,
            membership__user_id=principal.user_id,
        ).afirst()
        return self._agent is not None

    async def on_authenticated(self) -> None:
        principal, agent = self._require_session()
        await self.join(f"org.{principal.organisation_id}.agents")
        await self.join(f"agent.{agent.id}")

        await self.send_json(
            {
                "type": "agent.hello",
                "agent_id": str(agent.id),
                "organisation_id": str(principal.organisation_id),
                "status": (await self._current_presence()).value,
            }
        )

    def _require_session(self) -> tuple[SecurityContext, AgentProfile]:
        agent = self._agent
        if agent is None:
            raise RuntimeError("Agent websocket is not connected.")

        return self.require_principal, agent

    async def _current_presence(self) -> PresenceStatus:
        principal, agent = self._require_session()
        return await get_presence(
            organisation_id=principal.organisation_id,
            agent_id=agent.id,
        )

    async def handle_frame(self, frame: ClientFrame) -> None:
        principal, agent = self._require_session()

        if frame.type == "presence.heartbeat":
            await touch_presence(
                organisation_id=principal.organisation_id,
                agent_id=agent.id,
            )
            await self._send_presence()
            return

        if frame.type == "presence.set":
            try:
                requested = PresenceStatus(frame.payload.get("status"))
            except ValueError:
                await self.send_error(
                    "invalid_payload",
                    "Invalid presence status.",
                    request_id=frame.request_id,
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
            await self._send_presence(effective)

            return

        await super().handle_frame(frame)

    async def _send_presence(self, status: PresenceStatus | None = None) -> None:
        status = status or await self._current_presence()
        await self.send_json(
            {
                "type": "agent.presence",
                "status": status.value,
                "active_interactions": await self._active_interactions(),
            }
        )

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

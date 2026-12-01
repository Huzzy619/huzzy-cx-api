"""Desk WebSocket.

Offer rings, queue metrics, and summary.ready stay on this socket. Personal
toasts use the user group. Offline SMS and email are not frames here.

Auth, heartbeat, expiry and revocation are handled by ``SecureConsumer``; the
URL carries no token.
"""

from django.utils import timezone

from apps.agents.models import WorkspaceClientSession
from apps.common.ws import SecureConsumer
from apps.common.ws.schemas import ClientFrame
from apps.workforce.models import AgentProfile

# Console personas with live surfaces (RT-01).
LIVE_ROLES = frozenset({"agent", "supervisor", "qa", "owner", "admin"})

# Server-produced frames. A browser cannot inject them.
SERVER_ONLY_FRAMES = frozenset({"summary.ready", "notification.toast"})


class WorkspaceConsumer(SecureConsumer):
    ALLOWED_ROLES = LIVE_ROLES

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._agent: AgentProfile | None = None
        self._session_id = None

    async def on_authenticated(self) -> None:
        principal = self.require_principal
        self._agent = await self._load_agent()
        # Groups stay scoped: owners and admins join only the org and user
        # groups, never another agent's offers.
        await self.join(f"org.{principal.organisation_id}.workspace")
        if principal.user_id:
            await self.join(f"user.{principal.user_id}.workspace")
        if self._agent is not None:
            await self.join(f"agent.{self._agent.id}.workspace")
        self._session_id = await self._open_session()
        await self.send_json(
            {
                "type": "presence",
                "payload": {
                    "organisation_id": str(principal.organisation_id),
                    "agent_id": str(self._agent.id) if self._agent else None,
                },
            }
        )

    async def on_disconnected(self, code) -> None:  # noqa: ARG002
        if self._session_id:
            await self._close_session()

    async def handle_frame(self, frame: ClientFrame) -> None:
        if frame.type in SERVER_ONLY_FRAMES:
            return
        await super().handle_frame(frame)

    async def workspace_frame(self, event: dict) -> None:
        await self.send_json(
            {"type": event.get("frame"), "payload": event.get("payload", {})}
        )

    async def _load_agent(self) -> AgentProfile | None:
        principal = self.require_principal
        if principal.role != "agent":
            return None
        return await AgentProfile.objects.filter(
            organisation_id=principal.organisation_id,
            membership__user_id=principal.user_id,
        ).afirst()

    async def _open_session(self):
        principal = self.require_principal
        client_type = (
            WorkspaceClientSession.ClientType.SUPERVISOR_CONSOLE
            if principal.role == "supervisor"
            else WorkspaceClientSession.ClientType.AGENT_DESKTOP
        )
        row = await WorkspaceClientSession.objects.acreate(
            organisation_id=principal.organisation_id,
            user_id=principal.user_id,
            connection_id=self.channel_name,
            client_type=client_type,
        )
        return row.id

    async def _close_session(self) -> None:
        await WorkspaceClientSession.objects.filter(pk=self._session_id).aupdate(
            disconnected_at=timezone.now()
        )

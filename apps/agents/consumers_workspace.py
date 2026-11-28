"""Desk WebSocket.

Offer rings, queue metrics, and summary.ready stay on this socket. Personal
toasts use the user group. Offline SMS and email are not frames here.
"""

import logging
from urllib.parse import parse_qs

from channels.generic.websocket import AsyncJsonWebsocketConsumer
from django.utils import timezone

from apps.agents.models import WorkspaceClientSession
from apps.common.exceptions import KoraError
from apps.common.security import SecurityContext, resolve_security_context_from_token
from apps.common.ws import ReleasesDbConnections
from apps.identity.tokens import TokenError
from apps.workforce.models import AgentProfile

logger = logging.getLogger(__name__)

# Console personas with live surfaces (RT-01).
LIVE_ROLES = {"agent", "supervisor", "qa", "owner", "admin"}


class WorkspaceConsumer(ReleasesDbConnections, AsyncJsonWebsocketConsumer):
    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._principal: SecurityContext | None = None
        self._agent: AgentProfile | None = None
        self._groups: list[str] = []
        self._session_id = None

    async def connect(self) -> None:
        token = self._token()
        if not token:
            await self.close(code=4001)
            return
        try:
            principal = await resolve_security_context_from_token(token=token)
        except (TokenError, KoraError) as exc:
            logger.info("Rejected workspace socket: %s", exc)
            await self.close(code=4001)
            return
        # Groups stay scoped: owners and admins join only the org and user
        # groups, never another agent's offers.
        if principal.role not in LIVE_ROLES:
            await self.close(code=4003)
            return
        self._principal = principal
        agent = await self._load_agent()
        self._agent = agent
        org_group = f"org.{principal.organisation_id}.workspace"
        self._groups = [org_group]
        if principal.user_id:
            self._groups.append(f"user.{principal.user_id}.workspace")
        if agent is not None:
            self._groups.append(f"agent.{agent.id}.workspace")
        for group in self._groups:
            await self.channel_layer.group_add(group, self.channel_name)
        self._session_id = await self._open_session()
        await self.accept()
        await self.send_json(
            {
                "type": "presence",
                "payload": {
                    "organisation_id": str(principal.organisation_id),
                    "agent_id": str(agent.id) if agent else None,
                },
            }
        )

    async def disconnect(self, code) -> None:  # noqa: ARG002
        for group in self._groups:
            await self.channel_layer.group_discard(group, self.channel_name)
        if self._session_id:
            await self._close_session()

    async def receive_json(self, content: dict, **kwargs) -> None:  # noqa: ARG002
        # Server-produced frames. A browser cannot inject them.
        if content.get("type") in {"summary.ready", "notification.toast"}:
            return
        await self.send_json(
            {"type": "error", "payload": {"message": "Unknown frame."}}
        )

    async def workspace_frame(self, event: dict) -> None:
        await self.send_json(
            {"type": event.get("frame"), "payload": event.get("payload", {})}
        )

    def _token(self) -> str | None:
        query = parse_qs(self.scope.get("query_string", b"").decode())
        values = query.get("token")
        return values[0] if values else None

    async def _load_agent(self) -> AgentProfile | None:
        principal = self._principal
        if principal is None or principal.role != "agent":
            return None
        return await AgentProfile.objects.filter(
            organisation_id=principal.organisation_id,
            membership__user_id=principal.user_id,
        ).afirst()

    async def _open_session(self):
        principal = self._principal
        if principal is None:
            raise RuntimeError("Workspace websocket is not connected.")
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

"""Desk WebSocket.

Offer rings, queue metrics, and summary.ready stay on this socket. Personal
toasts use the user group. Offline SMS and email are not frames here.
"""

from __future__ import annotations

import logging
from urllib.parse import parse_qs

from channels.generic.websocket import AsyncJsonWebsocketConsumer
from django.utils import timezone

from apps.agents.models import WorkspaceClientSession
from apps.common.exceptions import KoraError
from apps.common.security import resolve_security_context_from_token
from apps.identity.tokens import TokenError
from apps.workforce.models import AgentProfile

logger = logging.getLogger(__name__)


class WorkspaceConsumer(AsyncJsonWebsocketConsumer):
    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._principal = None
        self._agent = None
        self._groups: list[str] = []
        self._session_id = None

    async def connect(self) -> None:
        token = self._token()
        if not token:
            await self.close(code=4001)
            return
        try:
            self._principal = await resolve_security_context_from_token(token=token)
        except (TokenError, KoraError) as exc:
            logger.info("Rejected workspace socket: %s", exc)
            await self.close(code=4001)
            return
        if self._principal.role not in {"agent", "supervisor"}:
            await self.close(code=4003)
            return
        self._agent = await self._load_agent()
        org_group = f"org.{self._principal.organisation_id}.workspace"
        self._groups = [org_group]
        if self._principal.user_id:
            self._groups.append(f"user.{self._principal.user_id}.workspace")
        if self._agent is not None:
            self._groups.append(f"agent.{self._agent.id}.workspace")
        for group in self._groups:
            await self.channel_layer.group_add(group, self.channel_name)
        self._session_id = await self._open_session()
        await self.accept()
        await self.send_json(
            {
                "type": "presence",
                "payload": {
                    "organisation_id": str(self._principal.organisation_id),
                    "agent_id": str(self._agent.id) if self._agent else None,
                },
            }
        )

    async def disconnect(self, close_code) -> None:  # noqa: ARG002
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

    async def _load_agent(self):
        if self._principal.role != "agent":
            return None
        return await AgentProfile.objects.filter(
            organisation_id=self._principal.organisation_id,
            membership__user_id=self._principal.user_id,
        ).afirst()

    async def _open_session(self):
        client_type = (
            WorkspaceClientSession.ClientType.SUPERVISOR_CONSOLE
            if self._principal.role == "supervisor"
            else WorkspaceClientSession.ClientType.AGENT_DESKTOP
        )
        row = await WorkspaceClientSession.objects.acreate(
            organisation_id=self._principal.organisation_id,
            user_id=self._principal.user_id,
            connection_id=self.channel_name,
            client_type=client_type,
        )
        return row.id

    async def _close_session(self) -> None:
        await WorkspaceClientSession.objects.filter(pk=self._session_id).aupdate(
            disconnected_at=timezone.now()
        )

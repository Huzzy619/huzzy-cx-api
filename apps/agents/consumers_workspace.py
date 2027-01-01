"""Desk WebSocket.

Offer rings, queue metrics, and summary.ready stay on this socket. Personal
toasts use the user group. Offline SMS and email are not frames here.

Auth, heartbeat, expiry and revocation are handled by ``SecureConsumer``; the
URL carries no token.
"""

import asyncio

from django.utils import timezone

from apps.actions.live import approvals_group, can_decide
from apps.agents.models import WorkspaceClientSession
from apps.assistant.live import watching
from apps.assistant.live.lines import live_group
from apps.common.ws import SecureConsumer, buffer
from apps.common.ws.schemas import ClientFrame
from apps.routing.floor_live import can_watch_floor, floor_group
from apps.workforce.models import AgentProfile

# Console personas with live surfaces (RT-01).
LIVE_ROLES = frozenset({"agent", "supervisor", "qa", "owner", "admin", "finance"})
# Finance connects for approvals only (M10): their own and approval frames,
# never the workspace's conversations.
APPROVALS_ONLY_ROLES = frozenset({"finance"})

# Server-produced frames. A browser cannot inject them.
SERVER_ONLY_FRAMES = frozenset({"summary.ready", "notification.toast"})


class WorkspaceConsumer(SecureConsumer):
    ALLOWED_ROLES = LIVE_ROLES

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._agent: AgentProfile | None = None
        self._session_id = None
        # Live conversations this socket watches (AK06): their lines and summaries.
        self._watching: set[str] = set()

    async def on_authenticated(self) -> None:
        """Join the live channels this person may hear, then send their presence.

        Which channels depends on role: people who only approve do not get the
        organisation's conversation updates, and only floor watchers and approvers get
        theirs.
        """

        principal = self.require_principal
        self._agent = await self._load_agent()

        # Groups stay scoped: owners and admins join only the org and user
        # groups, never another agent's offers.
        if principal.role not in APPROVALS_ONLY_ROLES:
            await self.join(f"org.{principal.organisation_id}.workspace")
        if principal.user_id:
            await self.join(f"user.{principal.user_id}.workspace")
        if self._agent is not None:
            await self.join(f"agent.{self._agent.id}.workspace")
        if can_watch_floor(principal.role):
            # Live floor frames (M09): queue.metrics, agent.presence.
            await self.join(floor_group(principal.organisation_id))
        if can_decide(principal.role) and principal.role:
            # approval.created / approval.decided for this role (M10).
            await self.join(approvals_group(principal.organisation_id, principal.role))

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
        for interaction_id in self._watching:
            await watching.stop(interaction_id, self.channel_name)

        self._watching.clear()

        if self._session_id:
            await self._close_session()

    async def handle_frame(self, frame: ClientFrame) -> None:
        if frame.type in SERVER_ONLY_FRAMES:
            return

        if frame.type == "resume":
            await self._resume(frame)
            return

        if frame.type in ("watch", "unwatch"):
            await self._follow(frame)
            return

        await super().handle_frame(frame)

    async def _follow(self, frame: ClientFrame) -> None:
        """Follow a live conversation, or stop (AK06, ASK-UI-30)."""

        interaction_id = watching.interaction_id_of(frame.payload)
        if interaction_id is None:
            await self.send_error(
                "invalid_frame", "Needs an interaction_id.", request_id=frame.request_id
            )
            return

        if frame.type == "unwatch":
            if interaction_id in self._watching:
                self._watching.discard(interaction_id)
                await self.leave(live_group(interaction_id))
                await watching.stop(interaction_id, self.channel_name)
            return

        if interaction_id in self._watching:
            await watching.keep(interaction_id, self.channel_name)
            return

        caught_up = await watching.start(
            self.require_principal, interaction_id, self.channel_name
        )
        if caught_up is None:
            await self.send_error(
                "forbidden",
                "You can't follow this conversation.",
                request_id=frame.request_id,
            )
            return

        self._watching.add(interaction_id)
        await self.join(live_group(interaction_id))
        await self.send_json({"type": "watch.ok", "payload": caught_up})

    async def _resume(self, frame: ClientFrame) -> None:
        """MOB-BE-21: replay this socket's groups from ``since`` (minus ``last_id``),
        or ``resume.gap`` so the client refetches everything."""

        since = frame.payload.get("since")
        if not isinstance(since, (int, float)) or isinstance(since, bool):
            await self.send_error(
                "invalid_frame",
                "resume needs a numeric since.",
                request_id=frame.request_id,
            )
            return

        last_id = frame.payload.get("last_id")
        frames = await asyncio.to_thread(
            buffer.replay,
            list(self._joined),
            int(since),
            None,
            last_id if isinstance(last_id, str) else None,
        )
        if frames is None:
            await self.send_json({"type": "resume.gap", "payload": {}})
            return

        for wire in frames:
            await self.send_json(wire)

        await self.send_json(
            {"type": "resume.ok", "payload": {"replayed": len(frames)}}
        )

    async def workspace_frame(self, event: dict) -> None:
        wire = {"type": event.get("frame"), "payload": event.get("payload", {})}

        if event.get("id"):
            wire["id"] = event["id"]
            wire["ts"] = event.get("ts")

        await self.send_json(wire)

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

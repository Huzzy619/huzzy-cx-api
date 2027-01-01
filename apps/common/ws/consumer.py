"""``SecureConsumer``: the one base every Kora WebSocket consumer extends.

Auth
    Browsers cannot set headers on a WebSocket, and a token in the URL ends up
    in access logs, proxy logs and history. So the socket URL carries nothing:

    - browser: connect, then send ``{"type": "auth", "token": "<access>"}`` as
      the first frame, within ``AUTH_TIMEOUT_S``;
    - server-side clients may send ``Authorization: Bearer <access>`` instead.

    Either way the token goes through ``resolve_security_context_from_token``,
    the same path HTTP uses (revocation, membership, org active). API keys are
    refused. Sending another ``auth`` frame later refreshes the session in-band,
    so a socket outlives the access-token TTL without reconnecting.

Lifetime
    Every frame is rate limited, schema-validated, and checked for expiry. A
    background monitor closes sockets that stop pinging, whose token expired,
    or whose token/membership was revoked (re-checked every
    ``REVALIDATE_EVERY_S``, not per frame, to keep the DB out of the hot path).

Sending
    ``send``/``send_json`` drop frames once the client is gone instead of
    raising ``RuntimeError`` from a late send.

Subclasses set ``ALLOWED_ROLES`` and override ``authorise``,
``on_authenticated``, ``handle_frame`` and ``on_disconnected``.
"""

import asyncio
import contextlib
import json
import logging
import time
from datetime import datetime
from typing import Any

from channels.generic.websocket import AsyncJsonWebsocketConsumer
from django.utils import timezone
from pydantic import ValidationError

from apps.common.exceptions import KoraError
from apps.common.security import SecurityContext, resolve_security_context_from_token
from apps.common.ws.codes import CloseCode
from apps.common.ws.db import ReleasesDbConnections, release_db_connections
from apps.common.ws.middleware import bearer_from_headers
from apps.common.ws.schemas import ClientFrame
from apps.identity.tokens import TokenError

logger = logging.getLogger(__name__)


class SecureConsumer(ReleasesDbConnections, AsyncJsonWebsocketConsumer):
    # Roles that may open this socket. Empty means nobody can.
    ALLOWED_ROLES: frozenset[str] = frozenset()

    AUTH_TIMEOUT_S: float = 5.0
    HEARTBEAT_INTERVAL_S: float = 30.0
    MAX_MISSED_HEARTBEATS: int = 2
    REVALIDATE_EVERY_S: float = 60.0
    # Treat the token as expired this many seconds early (clock skew).
    EXPIRY_SKEW_S: float = 10.0
    # Token bucket: burst of RATE_LIMIT_FRAMES, refilled over RATE_LIMIT_WINDOW_S.
    RATE_LIMIT_FRAMES: int = 20
    RATE_LIMIT_WINDOW_S: float = 1.0
    MAX_FRAME_BYTES: int = 64 * 1024

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.principal: SecurityContext | None = None
        self._token: str | None = None
        self._live = False
        self._joined: list[str] = []
        self._auth_timer: asyncio.Task | None = None
        self._monitor: asyncio.Task | None = None
        self.last_activity = time.monotonic()
        self._last_validated = time.monotonic()
        self._bucket = float(self.RATE_LIMIT_FRAMES)
        self._bucket_at = time.monotonic()

    # ------------------------------------------------------------------
    # Subclass hooks
    # ------------------------------------------------------------------
    async def authorise(self, principal: SecurityContext) -> bool:  # noqa: ARG002
        """Extra checks after the role gate. Return False to close with 4003."""

        return True

    async def on_authenticated(self) -> None:
        """Join groups and send the hello frame. ``self.principal`` is set."""

    async def handle_frame(self, frame: ClientFrame) -> None:
        await self.send_error(
            "unknown_frame", "Unknown frame.", request_id=frame.request_id
        )

    async def on_disconnected(self, code: int) -> None:
        """Release per-socket state. Runs only for authenticated sockets."""

    # ------------------------------------------------------------------
    # Helpers for subclasses
    # ------------------------------------------------------------------
    @property
    def require_principal(self) -> SecurityContext:
        if self.principal is None:
            raise RuntimeError("WebSocket is not authenticated.")
        return self.principal

    async def join(self, group: str) -> None:
        await self.channel_layer.group_add(group, self.channel_name)
        self._joined.append(group)

    async def leave(self, group: str) -> None:
        await self.channel_layer.group_discard(group, self.channel_name)
        if group in self._joined:
            self._joined.remove(group)

    async def send_error(
        self,
        code: str,
        message: str,
        *,
        request_id: str | None = None,
        details: Any = None,
    ) -> None:
        payload: dict[str, Any] = {"code": code, "message": message}

        if details is not None:
            payload["details"] = details

        frame: dict[str, Any] = {"type": "error", "payload": payload}

        if request_id is not None:
            frame["request_id"] = request_id

        await self.send_json(frame)

    # ------------------------------------------------------------------
    # Connection lifecycle
    # ------------------------------------------------------------------
    async def connect(self) -> None:
        # Accept first so a rejection can carry a close code the client reads.
        await self.accept()
        token = bearer_from_headers(self.scope)
        if token:
            await self._authenticate(token)
            return

        self._auth_timer = asyncio.create_task(self._auth_deadline())

    async def accept(self, *args, **kwargs) -> None:
        await super().accept(*args, **kwargs)
        self._live = True

    async def close(self, *args, **kwargs) -> None:
        self._live = False
        # The transport may already be gone (client dropped mid-handler).
        with contextlib.suppress(RuntimeError):
            await super().close(*args, **kwargs)

    async def websocket_disconnect(self, message) -> None:
        # Mark dead before disconnect() runs so in-flight sends become no-ops.
        self._live = False
        await super().websocket_disconnect(message)

    async def disconnect(self, code) -> None:
        self._live = False
        for task in (self._auth_timer, self._monitor):
            if task is not None:
                task.cancel()

        for group in self._joined:
            await self.channel_layer.group_discard(group, self.channel_name)

        self._joined = []
        if self.principal is not None:
            await self.on_disconnected(code)

    # ------------------------------------------------------------------
    # Guarded sends
    # ------------------------------------------------------------------
    def _log_send_dropped(self) -> None:
        self._live = False
        logger.info(
            "WebSocket send dropped, socket closed user=%s path=%s",
            self.principal.user_id if self.principal else None,
            self.scope.get("path"),
        )

    async def send(self, text_data=None, bytes_data=None, close=False) -> None:
        if not self._live:
            return
        try:
            await super().send(text_data=text_data, bytes_data=bytes_data, close=close)
        except RuntimeError:
            self._log_send_dropped()

    async def send_json(self, content, close=False) -> None:
        # Overridden separately: AsyncJsonWebsocketConsumer.send_json calls
        # super().send, which resolves past this class in the MRO.
        if not self._live:
            return
        try:
            await super().send_json(content, close=close)
        except RuntimeError:
            self._log_send_dropped()

    # ------------------------------------------------------------------
    # Inbound frames
    # ------------------------------------------------------------------
    async def receive(self, text_data=None, bytes_data=None, **kwargs) -> None:  # noqa: ARG002
        """Check a frame before anything acts on it.

        Sending too fast closes the socket. A bad frame only gets an error back, so one
        client mistake does not drop the connection.
        """

        if not self._live:
            return

        if not self._take_rate_token():
            logger.info(
                "WebSocket rate limited user=%s path=%s",
                self.principal.user_id if self.principal else None,
                self.scope.get("path"),
            )

            await self.close(code=CloseCode.RATE_LIMITED)
            return

        if text_data is None or len(text_data) > self.MAX_FRAME_BYTES:
            await self.send_error("invalid_frame", "Expected a JSON text frame.")
            return

        try:
            content = json.loads(text_data)
        except ValueError:
            await self.send_error("invalid_frame", "Frame is not valid JSON.")
            return

        try:
            frame = ClientFrame.model_validate(content)
        except ValidationError as exc:
            await self.send_error(
                "invalid_frame",
                "Frame failed validation.",
                details=json.loads(exc.json(include_input=False, include_url=False)),
            )
            return

        await self._handle(frame)

    async def _handle(self, frame: ClientFrame) -> None:
        """Act on a checked frame.

        ``auth`` is the only frame allowed before sign-in. The token's expiry is
        checked on every later frame, because a socket can outlive its token.
        """

        self.last_activity = time.monotonic()

        if frame.type == "auth":
            if not frame.token:
                await self.send_error(
                    "invalid_frame",
                    "auth frame needs a token.",
                    request_id=frame.request_id,
                )
                return

            await self._authenticate(frame.token)
            return

        if self.principal is None:
            # Anything before auth is a protocol violation.
            await self.close(code=CloseCode.UNAUTHENTICATED)
            return

        if self._expired():
            await self._close_expired()
            return

        if frame.type == "ping":
            pong: dict[str, Any] = {"type": "pong", "payload": {}}

            if frame.request_id is not None:
                pong["request_id"] = frame.request_id

            await self.send_json(pong)
            return

        try:
            await self.handle_frame(frame)
        except Exception:
            logger.exception(
                "WebSocket frame handler failed type=%s user=%s path=%s",
                frame.type,
                self.principal.user_id,
                self.scope.get("path"),
            )
            await self.send_error(
                "internal_error", "Something went wrong.", request_id=frame.request_id
            )

    # ------------------------------------------------------------------
    # Auth
    # ------------------------------------------------------------------
    async def _authenticate(self, token: str) -> None:
        refreshing = self.principal is not None

        try:
            principal = await resolve_security_context_from_token(
                token=token, allow_api_keys=False
            )
        except (TokenError, KoraError) as exc:
            logger.info(
                "WebSocket auth rejected path=%s refresh=%s reason=%s",
                self.scope.get("path"),
                refreshing,
                exc,
            )

            await self.send_error("unauthenticated", "Invalid or expired token.")
            await self.close(code=CloseCode.UNAUTHENTICATED)

            return

        if refreshing:
            if not self._same_identity(principal):
                logger.warning(
                    "WebSocket auth refresh changed identity user=%s path=%s",
                    self.require_principal.user_id,
                    self.scope.get("path"),
                )

                await self.send_error(
                    "unauthenticated", "Refresh token belongs to another session."
                )
                await self.close(code=CloseCode.UNAUTHENTICATED)

                return

            self.principal = principal
            self._token = token
            self._last_validated = time.monotonic()
            await self._send_auth_ok()

            return

        if principal.role not in self.ALLOWED_ROLES or not await self.authorise(
            principal
        ):
            logger.info(
                "WebSocket forbidden role=%s user=%s path=%s",
                principal.role,
                principal.user_id,
                self.scope.get("path"),
            )

            await self.send_error("forbidden", "This socket is not available to you.")
            await self.close(code=CloseCode.FORBIDDEN)

            return

        if self._auth_timer is not None:
            self._auth_timer.cancel()
            self._auth_timer = None

        self.principal = principal
        self._token = token
        self._last_validated = time.monotonic()
        await self._send_auth_ok()
        await self.on_authenticated()
        self._monitor = asyncio.create_task(self._watch())

    def _same_identity(self, principal: SecurityContext) -> bool:
        current = self.require_principal
        return (
            principal.user_id == current.user_id
            and principal.organisation_id == current.organisation_id
            and principal.membership_id == current.membership_id
            and principal.role == current.role
        )

    async def _send_auth_ok(self) -> None:
        expires_at = self.require_principal.expires_at
        await self.send_json(
            {
                "type": "auth.ok",
                "payload": {
                    "expires_at": expires_at.isoformat()
                    if isinstance(expires_at, datetime)
                    else None,
                    "heartbeat_interval_s": self.HEARTBEAT_INTERVAL_S,
                },
            }
        )

    def _expired(self) -> bool:
        principal = self.principal
        expires_at = principal.expires_at if principal else None
        if not isinstance(expires_at, datetime):
            return True  # JWTs always carry exp; anything else is invalid.

        return timezone.now().timestamp() > expires_at.timestamp() - self.EXPIRY_SKEW_S

    async def _close_expired(self) -> None:
        await self.send_json({"type": "auth.expired", "payload": {}})
        await self.close(code=CloseCode.UNAUTHENTICATED)

    async def _still_valid(self) -> bool:
        """Re-run the full token check: catches revocation and lost membership."""

        if self._token is None:
            return False

        try:
            principal = await resolve_security_context_from_token(
                token=self._token, allow_api_keys=False
            )
        except TokenError, KoraError:
            return False
        finally:
            # Runs outside dispatch(), so ReleasesDbConnections does not cover it.
            await release_db_connections()

        return self._same_identity(principal)

    # ------------------------------------------------------------------
    # Background tasks
    # ------------------------------------------------------------------
    async def _auth_deadline(self) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.sleep(self.AUTH_TIMEOUT_S)
            if self.principal is None and self._live:
                logger.info("WebSocket auth timeout path=%s", self.scope.get("path"))
                await self.close(code=CloseCode.TIMEOUT)

    async def _watch(self) -> None:
        allowed_idle = self.HEARTBEAT_INTERVAL_S * self.MAX_MISSED_HEARTBEATS
        with contextlib.suppress(asyncio.CancelledError):
            while self._live:
                await asyncio.sleep(self.HEARTBEAT_INTERVAL_S)

                if not self._live:
                    return

                now = time.monotonic()
                if now - self.last_activity > allowed_idle:
                    logger.info(
                        "WebSocket heartbeat timeout user=%s path=%s",
                        self.require_principal.user_id,
                        self.scope.get("path"),
                    )

                    await self.close(code=CloseCode.TIMEOUT)
                    return

                if self._expired():
                    await self._close_expired()
                    return

                if now - self._last_validated >= self.REVALIDATE_EVERY_S:
                    self._last_validated = now
                    if not await self._still_valid():
                        logger.info(
                            "WebSocket session revoked user=%s path=%s",
                            self.require_principal.user_id,
                            self.scope.get("path"),
                        )

                        await self.send_json({"type": "auth.revoked", "payload": {}})
                        await self.close(code=CloseCode.REVOKED)

                        return

    def _take_rate_token(self) -> bool:
        now = time.monotonic()
        refill = (now - self._bucket_at) * (
            self.RATE_LIMIT_FRAMES / self.RATE_LIMIT_WINDOW_S
        )
        self._bucket = min(float(self.RATE_LIMIT_FRAMES), self._bucket + refill)
        self._bucket_at = now
        if self._bucket < 1:
            return False

        self._bucket -= 1
        return True

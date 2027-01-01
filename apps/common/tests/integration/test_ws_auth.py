"""SecureConsumer: socket auth never rides the URL, and sessions stay checked.

Modelled on Lifteller's ``test_websocket_auth.py`` and extended for first-frame
auth, in-band refresh, revocation, heartbeat and rate limiting.
"""

import asyncio
from datetime import timedelta

import pytest
from channels.routing import URLRouter
from channels.testing import WebsocketCommunicator
from django.test import override_settings
from django.urls import path
from django.utils import timezone

from apps.common.ws import CloseCode, SecureConsumer, websocket_application
from apps.common.ws.schemas import ClientFrame
from apps.identity.models import OrganisationMembership, RevokedAccessToken
from testkit import factories
from testkit.tokens import aissue_hs256_token, decode_token
from testkit.ws import open_socket

pytestmark = pytest.mark.integration

SECRET = "ws-auth-test-secret"
AUTH = dict(
    AUTH_JWT_SECRET=SECRET,
    AUTH_TOKEN_SECRET=SECRET,
    AUTH_JWT_ALGORITHM="HS256",
    FRONTEND_URL="https://console.example.com",
)


class ProbeConsumer(SecureConsumer):
    ALLOWED_ROLES = frozenset({"owner", "agent"})
    AUTH_TIMEOUT_S = 0.3

    async def on_authenticated(self) -> None:
        await self.send_json(
            {"type": "hello", "payload": {"user_id": self.require_principal.user_id}}
        )

    async def handle_frame(self, frame: ClientFrame) -> None:
        if frame.type == "echo":
            await self.send_json({"type": "echo", "payload": frame.payload})
            return

        if frame.type == "boom":
            raise ValueError("secret internals")

        await super().handle_frame(frame)


class FastWatchConsumer(ProbeConsumer):
    HEARTBEAT_INTERVAL_S = 0.1
    MAX_MISSED_HEARTBEATS = 3
    REVALIDATE_EVERY_S = 0.0


class SkewedExpiryConsumer(ProbeConsumer):
    # Every token looks expired once authenticated.
    EXPIRY_SKEW_S = 10_000.0


class TightRateConsumer(ProbeConsumer):
    RATE_LIMIT_FRAMES = 3
    RATE_LIMIT_WINDOW_S = 60.0


async def _token(organisation, role=OrganisationMembership.Role.OWNER, **kwargs):
    user = await factories.UserFactory.create()
    await factories.MembershipFactory.create(
        organisation=organisation, user=user, role=role
    )

    token = await aissue_hs256_token(
        subject=str(user.pk),
        organisation_id=str(organisation.id),
        secret=SECRET,
        **kwargs,
    )

    return user, token


async def _closed_with(socket: WebsocketCommunicator, code: int, timeout=5):
    """Skip any frames until the close, then check its code."""

    while True:
        out = await socket.receive_output(timeout=timeout)
        if out["type"] == "websocket.close":
            assert out.get("code") == code, out
            return


pytestmark = [pytestmark, pytest.mark.django_db(transaction=True)]


@override_settings(**AUTH)
async def test_first_frame_auth_gets_auth_ok_then_hello(db, organisation):
    user, token = await _token(organisation)
    socket = await open_socket(ProbeConsumer.as_asgi(), "/ws/probe", token)
    hello = await socket.receive_json_from()
    assert hello == {"type": "hello", "payload": {"user_id": str(user.pk)}}
    await socket.disconnect()


@override_settings(**AUTH)
async def test_bearer_header_authenticates_without_a_frame(db, organisation):
    _, token = await _token(organisation)
    socket = WebsocketCommunicator(
        ProbeConsumer.as_asgi(),
        "/ws/probe",
        headers=[(b"authorization", f"Bearer {token}".encode())],
    )

    assert (await socket.connect())[0] is True
    assert (await socket.receive_json_from())["type"] == "auth.ok"
    assert (await socket.receive_json_from())["type"] == "hello"
    await socket.disconnect()


@override_settings(**AUTH)
async def test_query_string_token_is_ignored(db, organisation):
    _, token = await _token(organisation)
    socket = WebsocketCommunicator(ProbeConsumer.as_asgi(), f"/ws/probe?token={token}")
    assert (await socket.connect())[0] is True
    # Never authenticated: the auth deadline closes it.
    await _closed_with(socket, CloseCode.TIMEOUT)


@override_settings(**AUTH)
async def test_non_auth_first_frame_closes(db, organisation):  # noqa: ARG001
    socket = WebsocketCommunicator(ProbeConsumer.as_asgi(), "/ws/probe")
    assert (await socket.connect())[0] is True
    await socket.send_json_to({"type": "echo"})
    await _closed_with(socket, CloseCode.UNAUTHENTICATED)


@pytest.mark.parametrize("bad", ["bogus", "kora_live_not_for_sockets"])
@override_settings(**AUTH)
async def test_invalid_or_api_key_token_is_rejected(db, organisation, bad):  # noqa: ARG001
    socket = WebsocketCommunicator(ProbeConsumer.as_asgi(), "/ws/probe")
    assert (await socket.connect())[0] is True
    await socket.send_json_to({"type": "auth", "token": bad})
    error = await socket.receive_json_from()
    assert error["payload"]["code"] == "unauthenticated"
    await _closed_with(socket, CloseCode.UNAUTHENTICATED)


@override_settings(**AUTH)
async def test_revoked_token_is_rejected_on_connect(db, organisation):
    _, token = await _token(organisation)
    claims = decode_token(token)
    await RevokedAccessToken.objects.acreate(
        jti=claims.jti, expires_at=timezone.now() + timedelta(minutes=5)
    )
    socket = WebsocketCommunicator(ProbeConsumer.as_asgi(), "/ws/probe")
    await socket.connect()
    await socket.send_json_to({"type": "auth", "token": token})
    await _closed_with(socket, CloseCode.UNAUTHENTICATED)


@override_settings(**AUTH)
async def test_disallowed_role_is_forbidden(db, organisation):
    _, token = await _token(
        organisation, role=OrganisationMembership.Role.FINANCE_APPROVER
    )
    socket = WebsocketCommunicator(ProbeConsumer.as_asgi(), "/ws/probe")
    await socket.connect()
    await socket.send_json_to({"type": "auth", "token": token})
    error = await socket.receive_json_from()
    assert error["payload"]["code"] == "forbidden"
    await _closed_with(socket, CloseCode.FORBIDDEN)


@override_settings(**AUTH)
async def test_untrusted_origin_is_denied_before_accept(db, organisation):  # noqa: ARG001
    app = websocket_application(URLRouter([path("ws/probe", ProbeConsumer.as_asgi())]))
    evil = WebsocketCommunicator(
        app, "/ws/probe", headers=[(b"origin", b"https://evil.example.com")]
    )
    assert (await evil.connect())[0] is False

    good = WebsocketCommunicator(
        app, "/ws/probe", headers=[(b"origin", b"https://console.example.com")]
    )
    assert (await good.connect())[0] is True
    await good.disconnect()


@override_settings(**AUTH)
async def test_mobile_app_origin_is_not_judged_as_a_browser(db, organisation):  # noqa: ARG001
    """MOB-BE-20: React Native sets Origin to the socket's own host. Browsers
    cannot add X-Kora-Client to a WebSocket handshake, so it marks a native client."""

    app = websocket_application(URLRouter([path("ws/probe", ProbeConsumer.as_asgi())]))
    mobile = WebsocketCommunicator(
        app,
        "/ws/probe",
        headers=[
            (b"origin", b"https://api.example.com"),
            (b"x-kora-client", b"mobile/1.2.0 (ios)"),
        ],
    )

    assert (await mobile.connect())[0] is True
    await mobile.disconnect()

    # A malformed client header is a browser like any other.
    spoof = WebsocketCommunicator(
        app,
        "/ws/probe",
        headers=[
            (b"origin", b"https://evil.example.com"),
            (b"x-kora-client", b"mobile/1.2.0"),
        ],
    )

    assert (await spoof.connect())[0] is False


@override_settings(**AUTH)
async def test_refresh_with_same_identity_keeps_socket(db, organisation):
    user, token = await _token(organisation)
    socket = await open_socket(ProbeConsumer.as_asgi(), "/ws/probe", token)
    await socket.receive_json_from()  # hello

    fresh = await aissue_hs256_token(
        subject=str(user.pk),
        organisation_id=str(organisation.id),
        secret=SECRET,
        ttl_seconds=3600,
    )

    await socket.send_json_to({"type": "auth", "token": fresh})
    ok = await socket.receive_json_from()
    assert ok["type"] == "auth.ok"
    assert ok["payload"]["expires_at"] == decode_token(fresh).expires_at.isoformat()
    await socket.send_json_to({"type": "echo", "payload": {"n": 1}})
    assert await socket.receive_json_from() == {"type": "echo", "payload": {"n": 1}}
    await socket.disconnect()


@override_settings(**AUTH)
async def test_refresh_with_another_identity_closes(db, organisation):
    _, token = await _token(organisation)
    _, other = await _token(organisation)
    socket = await open_socket(ProbeConsumer.as_asgi(), "/ws/probe", token)
    await socket.receive_json_from()
    await socket.send_json_to({"type": "auth", "token": other})
    await _closed_with(socket, CloseCode.UNAUTHENTICATED)


@override_settings(**AUTH)
async def test_expired_token_closes_on_next_frame(db, organisation):
    _, token = await _token(organisation)
    socket = await open_socket(SkewedExpiryConsumer.as_asgi(), "/ws/probe", token)
    await socket.receive_json_from()
    await socket.send_json_to({"type": "echo"})
    assert (await socket.receive_json_from())["type"] == "auth.expired"
    await _closed_with(socket, CloseCode.UNAUTHENTICATED)


@override_settings(**AUTH)
async def test_silent_client_is_closed_by_heartbeat(db, organisation):
    _, token = await _token(organisation)
    socket = await open_socket(FastWatchConsumer.as_asgi(), "/ws/probe", token)
    await socket.receive_json_from()
    await _closed_with(socket, CloseCode.TIMEOUT)


@override_settings(**AUTH)
async def test_ping_keeps_socket_alive_and_pongs(db, organisation):
    _, token = await _token(organisation)
    socket = await open_socket(FastWatchConsumer.as_asgi(), "/ws/probe", token)
    await socket.receive_json_from()

    for _ in range(5):
        await socket.send_json_to({"type": "ping", "request_id": "r1"})

        assert await socket.receive_json_from() == {
            "type": "pong",
            "payload": {},
            "request_id": "r1",
        }

        await asyncio.sleep(0.1)

    await socket.disconnect()


@override_settings(**AUTH)
async def test_revocation_while_open_closes_socket(db, organisation):
    _, token = await _token(organisation)
    socket = await open_socket(FastWatchConsumer.as_asgi(), "/ws/probe", token)
    await socket.receive_json_from()
    await RevokedAccessToken.objects.acreate(
        jti=decode_token(token).jti,
        expires_at=timezone.now() + timedelta(minutes=5),
    )
    assert (await socket.receive_json_from(timeout=5))["type"] == "auth.revoked"
    await _closed_with(socket, CloseCode.REVOKED)


@override_settings(**AUTH)
async def test_malformed_frames_get_errors_and_socket_stays_open(db, organisation):
    _, token = await _token(organisation)
    socket = await open_socket(ProbeConsumer.as_asgi(), "/ws/probe", token)
    await socket.receive_json_from()

    await socket.send_to(text_data="not json")
    assert (await socket.receive_json_from())["payload"]["code"] == "invalid_frame"

    await socket.send_json_to({"type": "echo", "unexpected": True})
    error = await socket.receive_json_from()
    assert error["payload"]["code"] == "invalid_frame"
    assert "details" in error["payload"]

    await socket.send_json_to({"type": "nope", "request_id": "x"})
    error = await socket.receive_json_from()
    assert error == {
        "type": "error",
        "payload": {"code": "unknown_frame", "message": "Unknown frame."},
        "request_id": "x",
    }

    await socket.send_json_to({"type": "echo", "payload": {"ok": True}})
    assert (await socket.receive_json_from())["type"] == "echo"
    await socket.disconnect()


@override_settings(**AUTH)
async def test_handler_errors_do_not_leak_internals(db, organisation):
    _, token = await _token(organisation)
    socket = await open_socket(ProbeConsumer.as_asgi(), "/ws/probe", token)
    await socket.receive_json_from()
    await socket.send_json_to({"type": "boom"})
    error = await socket.receive_json_from()
    assert error["payload"] == {
        "code": "internal_error",
        "message": "Something went wrong.",
    }
    await socket.disconnect()


@override_settings(**AUTH)
async def test_flooding_client_is_rate_limited(db, organisation):
    _, token = await _token(organisation)
    socket = await open_socket(TightRateConsumer.as_asgi(), "/ws/probe", token)
    await socket.receive_json_from()

    for _ in range(5):
        await socket.send_json_to({"type": "ping"})

    await _closed_with(socket, CloseCode.RATE_LIMITED)


async def test_send_after_client_dropped_is_swallowed():
    consumer = ProbeConsumer()

    async def gone(_message):
        raise RuntimeError("Unexpected ASGI message 'websocket.send'")

    consumer.base_send = gone
    consumer.scope = {"path": "/ws/probe"}
    consumer._live = True
    await consumer.send_json({"type": "x"})  # does not raise
    assert consumer._live is False
    await consumer.send_json({"type": "y"})  # now a no-op

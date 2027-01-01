"""The shared token starts a session; the session's own token does the rest."""

import json

import httpx
import pytest

from voice_worker.clients.kora_client import KoraApiError, KoraClient
from voice_worker.config.settings import WorkerSettings


def _client(handle):
    return KoraClient(
        WorkerSettings(voice_worker_token="shared"),
        client=httpx.AsyncClient(
            base_url="http://api/api/v1",
            headers={"Authorization": "Bearer shared"},
            transport=httpx.MockTransport(handle),
        ),
    )


def _platform(calls, *, credentials_status=200):
    def _handle(request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/api/v1")
        body = json.loads(request.content or b"{}")
        calls.append((path, request.headers["authorization"], body))

        if path.endswith("/sessions/initialize"):
            return httpx.Response(
                200, json={"organisation_id": "org-1", "voice_session_id": "vs-1"}
            )

        if path.endswith("/credentials"):
            return httpx.Response(credentials_status, json={"token": "session-token"})

        return httpx.Response(200, json={})

    return _handle


async def _initialise(client):
    return await client.initialize_session(
        provider_connection_id="c", provider_call_id="p", room_name="room-1"
    )


async def test_every_later_request_uses_the_session_token():
    calls: list = []
    client = _client(_platform(calls))

    await _initialise(client)
    await client.triage(voice_session_id="vs-1", transcript="hello")
    await client.run_voice_tool(
        voice_session_id="vs-1", tool_name="t", idempotency_key="k"
    )
    await client.request_handoff(voice_session_id="vs-1")
    await client.end_session(voice_session_id="vs-1")

    assert [(path, token) for path, token, _ in calls] == [
        ("/internal/voice/sessions/initialize", "Bearer shared"),
        ("/internal/voice/credentials", "Bearer shared"),
        ("/org-1/internal/voice/triage", "Bearer session-token"),
        ("/org-1/internal/voice/tools/run", "Bearer session-token"),
        ("/org-1/internal/routing/escalate", "Bearer session-token"),
        ("/org-1/internal/voice/sessions/vs-1/end", "Bearer session-token"),
    ]

    assert calls[1][2] == {"voice_session_id": "vs-1", "room_name": "room-1"}


async def test_a_job_without_a_session_token_does_not_start():
    client = _client(_platform([], credentials_status=403))
    with pytest.raises(KoraApiError):
        await _initialise(client)

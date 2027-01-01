"""Integration tests for the voice agent layer.

These exercise real PostgreSQL constraints (idempotency, unique config
versions) plus the tenant and verification boundaries the voice worker cannot
bypass.
"""

import asyncio

import httpx
import pytest
import respx
from asgiref.sync import sync_to_async
from django.test import override_settings

from apps.common.exceptions import ValidationError
from apps.customers.models import Customer
from apps.integrations.services.seed import seed_demo_openapi_source
from apps.routing.services import request_human_handoff
from apps.voice_agents.models import VoiceAgent, VoiceSession, VoiceToolInvocation
from apps.voice_agents.services.sessions.facade import (
    allowed_tools_for_session,
    end_voice_session,
    initialize_voice_session,
    mark_authentication_verified,
    publish_voice_agent_version,
)
from apps.voice_agents.tokens import issue_voice_worker_token
from apps.voice_agents.tools import execute_voice_tool
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient

pytestmark = pytest.mark.integration

MOCK = "http://mockoon:3001"
TXN = f"{MOCK}/v1/transactions/txn_demo_001"
REVERSED = {
    "transaction_id": "txn_demo_001",
    "amount": 20000,
    "currency": "NGN",
    "status": "REVERSED",
    "status_reason": "Duplicate debit reversed",
    "updated_at": "2026-10-31T12:00:00Z",
}


@pytest.fixture
def published_agent(db, organisation, contact_centre):
    agent = factories.VoiceAgentFactory(
        organisation=organisation, contact_centre=contact_centre
    )
    version = factories.VoiceAgentVersionFactory(voice_agent=agent, version=1)
    publish_voice_agent_version.sync(version=version)
    agent.refresh_from_db()

    return agent


@pytest.fixture
def voice_session(db, published_agent, channel_connection):
    return initialize_voice_session.sync(
        provider_connection_id=channel_connection.provider_account_id,
        provider_call_id="provider-call-voice-1",
        room_name="room-voice-1",
    )


# ---------------------------------------------------------------------------
# Configuration lifecycle
# ---------------------------------------------------------------------------


def test_publish_sets_active_version_and_emits_outbox(db, published_agent):
    from apps.common.outbox import OutboxEvent

    assert published_agent.active_version is not None
    assert published_agent.status == VoiceAgent.Status.ACTIVE
    assert OutboxEvent.objects.filter(
        event_type="voice_agent.published",
        aggregate_id=published_agent.id,
    ).exists()


def test_publish_is_idempotent(db, published_agent):
    version = published_agent.active_version
    again = publish_voice_agent_version.sync(version=version)
    assert again.id == version.id
    assert again.published_at == version.published_at


# ---------------------------------------------------------------------------
# Session initialisation
# ---------------------------------------------------------------------------


async def test_initialize_creates_session_and_interaction(
    db, published_agent, channel_connection
):
    session = await initialize_voice_session(
        provider_connection_id=channel_connection.provider_account_id,
        provider_call_id="provider-call-voice-init",
        room_name="room-init",
    )

    assert session.status == VoiceSession.Status.INITIALIZING
    assert session.interaction.provider_call_id == "provider-call-voice-init"
    assert session.voice_agent_version_id == published_agent.active_version_id
    # Config includes a verification-required tool.
    assert session.authentication_status == VoiceSession.AuthenticationStatus.PENDING
    assert "get_support_case" in allowed_tools_for_session(session)


async def test_initialize_is_idempotent_per_call(voice_session, channel_connection):
    again = await initialize_voice_session(
        provider_connection_id=channel_connection.provider_account_id,
        provider_call_id="provider-call-voice-1",
        room_name="room-voice-1",
    )
    assert again.id == voice_session.id


async def test_initialize_without_active_agent_is_rejected(db, channel_connection):
    with pytest.raises(ValidationError):
        await initialize_voice_session(
            provider_connection_id=channel_connection.provider_account_id,
            provider_call_id="provider-call-no-agent",
            room_name="room-no-agent",
        )


# ---------------------------------------------------------------------------
# Tool boundary
# ---------------------------------------------------------------------------


async def test_unverified_session_cannot_call_verified_tool(voice_session):
    result = await execute_voice_tool(
        session=voice_session,
        tool_name="get_support_case",
        idempotency_key="idem-1",
        payload={"reference": "CASE-1"},
    )

    assert result.status == "denied"
    invocation = await VoiceToolInvocation.objects.aget(pk=result.invocation_id)
    assert invocation.status == VoiceToolInvocation.Status.DENIED
    assert invocation.error_code == "identity_not_verified"


async def test_verified_session_can_call_tool(voice_session, organisation):
    customer = await Customer.objects.acreate(
        organisation=organisation, display_name="Ada"
    )
    await mark_authentication_verified(session=voice_session, customer=customer)
    await voice_session.arefresh_from_db()

    result = await execute_voice_tool(
        session=voice_session,
        tool_name="get_support_case",
        idempotency_key="idem-verified",
        payload={"reference": "CASE-2"},
    )

    assert result.status == "succeeded"
    assert result.output["found"] is False


async def test_knowledge_tool_allowed_without_verification(voice_session):
    result = await execute_voice_tool(
        session=voice_session,
        tool_name="search_approved_knowledge",
        idempotency_key="idem-knowledge",
        payload={"query": "card blocked"},
    )

    assert result.status == "succeeded"
    assert result.output["matches"] == []


async def test_tool_not_in_config_is_denied(voice_session, organisation):
    customer = await Customer.objects.acreate(
        organisation=organisation, display_name="Ada"
    )
    await mark_authentication_verified(session=voice_session, customer=customer)

    result = await execute_voice_tool(
        session=voice_session,
        tool_name="end_interaction",
        idempotency_key="idem-end",
        payload={},
    )

    assert result.status == "denied"
    assert result.output["error"] == "tool_not_enabled"


async def test_tool_execution_is_idempotent(voice_session, organisation):
    customer = await Customer.objects.acreate(
        organisation=organisation, display_name="Ada"
    )
    await mark_authentication_verified(session=voice_session, customer=customer)

    first = await execute_voice_tool(
        session=voice_session,
        tool_name="get_support_case",
        idempotency_key="idem-replay",
        payload={"reference": "CASE-3"},
    )

    second = await execute_voice_tool(
        session=voice_session,
        tool_name="get_support_case",
        idempotency_key="idem-replay",
        payload={"reference": "CASE-3"},
    )

    assert first.invocation_id == second.invocation_id
    assert (
        await VoiceToolInvocation.objects.filter(idempotency_key="idem-replay").acount()
        == 1
    )


@override_settings(
    ENTERPRISE_MOCK_BASE_URL=MOCK,
    USE_ENTERPRISE_MOCK=True,
    VOICE_WORKER_TOKEN="worker-token",
)
async def test_integration_tool_requires_verification(
    db, organisation, contact_centre, channel_connection
):
    await sync_to_async(seed_demo_openapi_source)(organisation)

    agent = await factories.VoiceAgentFactory.create(
        organisation=organisation, contact_centre=contact_centre
    )
    config = dict(factories.DEFAULT_VOICE_CONFIG)
    config["tools"] = ["verify_caller_identity"]
    config["integration_tools"] = ["getTransaction"]
    version = await factories.VoiceAgentVersionFactory.create(
        voice_agent=agent, version=1, config=config
    )
    await publish_voice_agent_version(version=version)

    session = await initialize_voice_session(
        provider_connection_id=channel_connection.provider_account_id,
        provider_call_id="provider-call-int-idv",
        room_name="room-int-idv",
    )

    session_token, _ = issue_voice_worker_token(
        organisation_id=organisation.id,
        voice_agent_id=agent.id,
        session_id=session.id,
    )

    client = AuthenticatedTestAsyncClient(token=session_token)
    url = f"/api/v1/{organisation.id}/internal/voice/tools/run"

    payload = {
        "voice_session_id": str(session.id),
        "tool_name": "getTransaction",
        "idempotency_key": "int-idv-pre",
        "payload": {"transaction_id": "txn_demo_001"},
    }

    response = await client.post(url, json=payload)
    assert response.status_code == 403
    assert response.json()["code"] == "idv_required"

    customer = await factories.CustomerFactory.create(organisation=organisation)
    await mark_authentication_verified(session=session, customer=customer)

    payload["idempotency_key"] = "int-idv-post"

    with respx.mock:
        respx.get(TXN).mock(return_value=httpx.Response(200, json=REVERSED))
        response = await client.post(url, json=payload)

    assert response.status_code == 200, response.content
    body = response.json()
    assert body["status"] == "succeeded"
    assert body["result"]["status"] == "REVERSED"


# ---------------------------------------------------------------------------
# Handoff
# ---------------------------------------------------------------------------


async def test_handoff_without_agents_returns_fallback(voice_session):
    outcome = await request_human_handoff(interaction=voice_session.interaction)
    assert outcome.status in {"OVERFLOW", "rejected"}
    assert outcome.fallback_message


# ---------------------------------------------------------------------------
# Session lifecycle
# ---------------------------------------------------------------------------


async def test_end_session_marks_ended_and_emits_outbox(voice_session):
    from apps.common.outbox import OutboxEvent

    ended = await end_voice_session(session=voice_session, reason="completed")
    assert ended.status == VoiceSession.Status.ENDED
    assert ended.ended_at is not None
    assert ended.termination_reason == "completed"
    assert await OutboxEvent.objects.filter(
        event_type="voice_session.ended",
        aggregate_id=voice_session.id,
    ).aexists()

    # Ending is idempotent and does not move ended_at on a second call.
    again = await end_voice_session(session=voice_session, reason="again")
    assert again.ended_at == ended.ended_at


# Tool invocations: one run per idempotency key, and none left unfinished.


def _fake_tool(monkeypatch, handler) -> None:
    monkeypatch.setattr(
        "apps.voice_agents.tools._resolve_handler", lambda name, config: handler
    )


async def _search(voice_session, key: str):
    return await execute_voice_tool(
        session=voice_session,
        tool_name="search_approved_knowledge",
        idempotency_key=key,
        payload={},
    )


async def test_replay_of_a_running_tool_does_not_run_it_again(
    voice_session, monkeypatch
):
    runs: list[str] = []
    replays = []

    async def handler(*, session, payload) -> dict:
        runs.append("run")

        if len(runs) == 1:
            replays.append(await _search(voice_session, "idem-running"))

        return {"ok": True}

    _fake_tool(monkeypatch, handler)

    result = await _search(voice_session, "idem-running")

    assert result.status == "succeeded"
    assert len(runs) == 1
    assert replays[0].status == "failed"
    assert replays[0].output == {"error": "tool_in_progress"}


@pytest.mark.parametrize("error", [RuntimeError, asyncio.CancelledError])
async def test_tool_that_dies_is_recorded_as_failed(voice_session, monkeypatch, error):
    async def handler(*, session, payload) -> dict:
        raise error("boom")

    _fake_tool(monkeypatch, handler)

    with pytest.raises(error):
        await _search(voice_session, "idem-dies")

    invocation = await VoiceToolInvocation.objects.aget(idempotency_key="idem-dies")
    assert invocation.status == VoiceToolInvocation.Status.FAILED
    assert invocation.error_code == "tool_failed"
    assert (await _search(voice_session, "idem-dies")).status == "failed"


async def test_concurrent_calls_with_one_key_run_the_tool_once(
    voice_session, monkeypatch
):
    runs: list[str] = []

    async def handler(*, session, payload) -> dict:
        runs.append("run")
        return {"ok": True}

    _fake_tool(monkeypatch, handler)

    results = await asyncio.gather(
        _search(voice_session, "idem-race"), _search(voice_session, "idem-race")
    )

    assert len(runs) == 1
    assert "succeeded" in {result.status for result in results}
    assert (
        await VoiceToolInvocation.objects.filter(idempotency_key="idem-race").acount()
        == 1
    )

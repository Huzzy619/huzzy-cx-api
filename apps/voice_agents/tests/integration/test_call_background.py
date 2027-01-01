"""A call's agent is told about the caller's earlier conversations."""

import pytest
from django.test import override_settings

from apps.customers.models import Customer, CustomerIdentifier, IdentityCheck
from apps.interactions.models import Interaction, InteractionSummary
from apps.telephony.models import InboundDid, SipTrunk
from apps.voice_agents.services.sessions.facade import publish_voice_agent_version
from apps.voice_agents.tokens import issue_voice_worker_token
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient

pytestmark = pytest.mark.integration

PHONE = "+2348012345678"
SHARED = "bootstrap-secret"
BASE = "/api/v1/internal/voice"


@pytest.fixture(autouse=True)
def _settings():
    with override_settings(
        VOICE_WORKER_TOKEN=SHARED, IDENTITY_VERIFICATION_DEMO_CODE="1234"
    ):
        yield


@pytest.fixture
def agent(db, organisation, contact_centre):
    IdentityCheck.objects.create(organisation=organisation, method="code")
    agent = factories.VoiceAgentFactory(
        organisation=organisation, contact_centre=contact_centre
    )
    version = factories.VoiceAgentVersionFactory(voice_agent=agent, version=1)
    version.config = {
        **version.config,
        "tools": ["verify_caller_identity"],
        "sub_agents": [{"name": "Cards", "system_prompt": "You handle cards."}],
    }

    version.save()
    publish_voice_agent_version.sync(version=version)

    return agent


@pytest.fixture
def spoke_before(db, organisation):
    customer = Customer.objects.create(organisation=organisation, display_name="Ada")
    CustomerIdentifier.objects.create(
        organisation=organisation,
        customer=customer,
        identifier_type=CustomerIdentifier.Type.PHONE,
        normalized_value=PHONE,
    )

    InteractionSummary.objects.create(
        organisation=organisation,
        interaction=factories.InteractionFactory(
            organisation=organisation,
            channel=Interaction.Channel.WHATSAPP,
            from_number=PHONE,
        ),
        memory_topic="card delivery",
        memory_note="Promised a new card by Friday.",
    )


@pytest.fixture
def number(db, organisation, contact_centre, channel_connection):
    trunk = SipTrunk.objects.create(
        organisation=organisation,
        contact_centre=contact_centre,
        name="trunk",
        livekit_trunk_id="ST_1",
        livekit_dispatch_rule_id="SDR_1",
    )
    return InboundDid.objects.create(
        organisation=organisation,
        trunk=trunk,
        e164=channel_connection.inbound_number,
        channel_connection=channel_connection,
    )


async def _start(
    agent, channel_connection
) -> tuple[AuthenticatedTestAsyncClient, dict]:
    client = AuthenticatedTestAsyncClient(token=SHARED)
    response = await client.post(
        f"{BASE}/sessions/initialize",
        json={
            "provider_connection_id": channel_connection.provider_account_id,
            "provider_call_id": "call-memory",
            "room_name": "room-memory",
            "sip": {
                "call_id": "call-memory",
                "trunk_id": "ST_1",
                "trunk_phone_number": channel_connection.inbound_number,
                "from_number": PHONE,
            },
        },
    )

    assert response.status_code == 200, response.text
    started = response.json()
    # From here on the worker uses the call's own credential.
    token, _ = issue_voice_worker_token(
        organisation_id=started["organisation_id"],
        voice_agent_id=agent.pk,
        session_id=started["voice_session_id"],
    )

    return AuthenticatedTestAsyncClient(token=token), started


async def _verify(client, started, factor, key):
    return await client.post(
        f"/api/v1/{started['organisation_id']}/internal/voice/tools/verify-identity",
        json={
            "voice_session_id": started["voice_session_id"],
            "factor": factor,
            "idempotency_key": key,
        },
    )


async def test_a_call_starts_with_the_topic_and_gets_the_rest_once_verified(
    agent, number, spoke_before, channel_connection
):
    client, started = await _start(agent, channel_connection)
    config = started["config"]
    for prompt in (config["system_prompt"], config["sub_agents"][0]["system_prompt"]):
        assert "WhatsApp: card delivery" in prompt
        assert "new card by" not in prompt

    assert "recall_past_conversations" in started["verified_tools"]
    assert "recall_past_conversations" not in started["unverified_tools"]
    described = [spec["name"] for spec in started["integration_tool_specs"]]
    assert "recall_past_conversations" in described

    sent = await _verify(client, started, "", "v0")
    assert sent.json()["status"] == "code_sent"

    checked = await client.post(
        f"/api/v1/{started['organisation_id']}/internal/voice/tools/verify-identity",
        json={
            "voice_session_id": started["voice_session_id"],
            "factor": "1234",
            "idempotency_key": "v1",
        },
    )

    assert checked.json()["status"] == "verified"
    assert "Promised a new card by Friday." in checked.json()["background"]


async def test_a_wrong_code_gives_no_background(
    agent, number, spoke_before, channel_connection
):
    client, started = await _start(agent, channel_connection)
    sent = await _verify(client, started, "", "v0")
    assert sent.json()["status"] == "code_sent"

    checked = await client.post(
        f"/api/v1/{started['organisation_id']}/internal/voice/tools/verify-identity",
        json={
            "voice_session_id": started["voice_session_id"],
            "factor": "0000",
            "idempotency_key": "v1",
        },
    )

    assert checked.json()["status"] == "failed"
    assert checked.json()["background"] == ""

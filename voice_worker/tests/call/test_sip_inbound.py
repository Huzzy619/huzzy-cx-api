"""A rule-dispatched agent learns the call from the SIP caller in the room."""

from unittest.mock import AsyncMock, MagicMock

import httpx
from livekit import rtc

from voice_worker.clients.kora_client import KoraClient
from voice_worker.config.settings import WorkerSettings
from voice_worker.jobs.job_metadata import resolve_call

_SIP = rtc.ParticipantKind.PARTICIPANT_KIND_SIP


def _ctx(attributes):
    ctx = MagicMock()
    ctx.room.name = "call-_+234801_abc"
    ctx.connect = AsyncMock()
    participant = MagicMock(attributes=attributes)
    ctx.wait_for_participant = AsyncMock(return_value=participant)

    return ctx


async def test_sip_rule_job_reads_the_caller_attributes():
    ctx = _ctx(
        {
            "sip.callID": "SCL_1",
            "sip.trunkID": "ST_1",
            "sip.trunkPhoneNumber": "+2348000000001",
            "sip.phoneNumber": "+2348011111111",
        }
    )

    call = await resolve_call(ctx, {"source": "sip_rule", "channel": "voice"})

    ctx.connect.assert_awaited_once()
    ctx.wait_for_participant.assert_awaited_once_with(kind=_SIP)
    assert call["room_name"] == "call-_+234801_abc"
    assert call["provider_connection_id"] == "ST_1"
    assert call["provider_call_id"] == "SCL_1"
    assert call["channel"] == "voice"

    assert call["sip"] == {
        "call_id": "SCL_1",
        "trunk_id": "ST_1",
        "trunk_phone_number": "+2348000000001",
        "from_number": "+2348011111111",
    }


async def test_api_dispatched_job_is_used_as_sent():
    ctx = _ctx({})
    metadata = {"provider_call_id": "sim-1", "channel": "voice"}
    assert await resolve_call(ctx, metadata) == metadata
    ctx.connect.assert_not_awaited()


async def test_initialise_sends_the_sip_block():
    sent: list = []

    def _handle(request: httpx.Request) -> httpx.Response:
        import json

        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"organisation_id": "org", "token": "t"})

    client = KoraClient(
        WorkerSettings(),
        client=httpx.AsyncClient(
            base_url="http://api", transport=httpx.MockTransport(_handle)
        ),
    )

    block = {"call_id": "SCL_1", "trunk_id": "ST_1", "trunk_phone_number": "+1"}
    await client.initialize_session(
        provider_connection_id="ST_1",
        provider_call_id="SCL_1",
        room_name="call-x",
        sip=block,
    )

    assert sent[0]["sip"] == block

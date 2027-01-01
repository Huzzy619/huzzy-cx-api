"""Outbound over LiveKit: dispatch the agent; the agent dials and reports."""

import json
from unittest.mock import AsyncMock, patch

import pytest
from django.utils import timezone

from apps.campaigns.models import DialAttempt
from apps.campaigns.services.dialling.engine import _record_dial_result
from apps.campaigns.services.dialling.outcome import report_dial_outcome
from apps.common.exceptions import NotFoundError
from apps.contact_centres.models import ChannelConnection
from apps.interactions.models import Interaction
from apps.telephony.models import InboundDid, SipTrunk
from apps.telephony.ports import OutboundCallResult
from apps.telephony.providers.livekit import LiveKitTelephonyAdapter
from apps.telephony.registry import get_telephony_adapter
from apps.telephony.services.livekit.control import LiveKitControl
from apps.voice_agents.models import VoiceSession
from apps.voice_agents.services.sessions.outbound import initialize_outbound_session
from testkit import factories

pytestmark = [pytest.mark.integration, pytest.mark.django_db(transaction=True)]

CALLER_ID = "+2348000000001"
CALLEE = "+2348011111111"


@pytest.fixture(autouse=True)
def _livekit(settings):
    settings.LIVEKIT_URL = "ws://livekit:7880"
    settings.LIVEKIT_API_KEY = "devkey"
    settings.LIVEKIT_API_SECRET = "secret_dev_key_koracx_32chars_min"


async def _outbound_number(organisation, contact_centre, *, outbound="ST_out"):
    trunk = await SipTrunk.objects.acreate(
        organisation=organisation,
        contact_centre=contact_centre,
        name="Out",
        provider="twilio",
        livekit_trunk_id="ST_in",
        livekit_outbound_trunk_id=outbound,
        status=SipTrunk.Status.ACTIVE,
    )

    connection = await ChannelConnection.objects.acreate(
        organisation=organisation,
        contact_centre=contact_centre,
        channel=ChannelConnection.Channel.VOICE,
        provider="twilio",
        provider_account_id=outbound or "ST_in",
        inbound_number=CALLER_ID,
        credential_reference="",
    )

    await InboundDid.objects.acreate(
        organisation=organisation,
        trunk=trunk,
        e164=CALLER_ID,
        channel_connection=connection,
    )

    return connection


async def _attempt(organisation, **extra):
    return await factories.DialAttemptFactory.create(
        organisation=organisation, provider_call_id="", **extra
    )


async def _place(connection, attempt, **metadata):
    return await LiveKitTelephonyAdapter.from_settings().place_call(
        connection=connection,
        target_number=CALLEE,
        metadata={"attempt_id": str(attempt.id), **metadata},
    )


def test_twilio_numbers_dial_through_livekit():
    assert isinstance(get_telephony_adapter("twilio"), LiveKitTelephonyAdapter)


async def test_place_call_dispatches_the_agent_with_the_number_to_dial(
    organisation, contact_centre
):
    connection = await _outbound_number(organisation, contact_centre)
    attempt = await _attempt(organisation)

    with patch.object(
        LiveKitControl, "create_agent_dispatch", new_callable=AsyncMock
    ) as dispatch:
        result = await _place(connection, attempt, voice_agent_version_id="v-1")

    assert result.status == "accepted"
    assert result.provider_call_id == f"out-{attempt.id}"
    sent = dispatch.await_args.kwargs
    assert sent["room_name"] == f"out-{attempt.id}"
    metadata = sent["metadata"]
    json.dumps(metadata)
    assert metadata["direction"] == "outbound"
    assert metadata["channel"] == "voice"
    assert metadata["provider_call_id"] == f"out-{attempt.id}"
    assert metadata["voice_agent_version_id"] == "v-1"

    assert metadata["outbound"] == {
        "attempt_id": str(attempt.id),
        "channel_connection_id": str(connection.id),
        "phone_number": CALLEE,
        "trunk_id": "ST_out",
        # The callee sees this number, not whichever number LiveKit picks first.
        "from_number": CALLER_ID,
    }


async def test_number_without_an_outbound_trunk_is_rejected(
    organisation, contact_centre
):
    connection = await _outbound_number(organisation, contact_centre, outbound="")
    attempt = await _attempt(organisation)

    with patch.object(
        LiveKitControl, "create_agent_dispatch", new_callable=AsyncMock
    ) as dispatch:
        result = await _place(connection, attempt)

    assert (result.status, result.error_code) == ("rejected", "missing_sip_trunk")
    dispatch.assert_not_awaited()


async def test_failed_dispatch_is_not_reported_as_dialled(organisation, contact_centre):
    connection = await _outbound_number(organisation, contact_centre)
    attempt = await _attempt(organisation)

    with patch.object(
        LiveKitControl, "create_agent_dispatch", side_effect=ConnectionError("x")
    ):
        result = await _place(connection, attempt)

    assert result.status == "unknown"


async def test_cancel_deletes_the_room(organisation, contact_centre):
    connection = await _outbound_number(organisation, contact_centre)

    with patch.object(LiveKitControl, "delete_room", new_callable=AsyncMock) as delete:
        result = await LiveKitTelephonyAdapter.from_settings().cancel_call(
            connection=connection, provider_call_id="out-1"
        )

    assert result.status == "accepted"
    delete.assert_awaited_once_with("out-1")


def test_the_dialled_participant_is_not_treated_as_an_inbound_call():
    body = json.dumps(
        {
            "id": "evt",
            "event": "participant_joined",
            "room": {"name": "out-123"},
            "participant": {
                "kind": "SIP",
                "attributes": {
                    "sip.callID": "SCL",
                    "sip.trunkID": "ST_out",
                    "sip.trunkPhoneNumber": CALLER_ID,
                },
            },
        }
    ).encode()

    adapter = LiveKitTelephonyAdapter.from_settings()
    assert adapter.parse_webhook(headers={}, body=body) == []


async def _dialled_call(organisation, contact_centre, *, recorded=True):
    """An attempt whose agent is in the room, as when it starts dialling."""

    connection = await _outbound_number(organisation, contact_centre)

    version = await factories.VoiceAgentVersionFactory.create(
        voice_agent=await factories.VoiceAgentFactory.create(
            organisation=organisation, contact_centre=contact_centre
        ),
        status="published",
        config={"greeting": "Hello", "tools": []},
    )

    attempt = await _attempt(organisation)
    room = f"out-{attempt.id}"

    async def _record():
        await _record_dial_result(
            attempt_id=attempt.id,
            connection=connection,
            target_number=CALLEE,
            result=OutboundCallResult(status="accepted", provider_call_id=room),
            now=timezone.now(),
        )

    if recorded:
        await _record()

    session = await initialize_outbound_session(
        attempt_id=attempt.id,
        channel_connection_id=connection.id,
        to_number=CALLEE,
        provider_call_id=room,
        room_name=room,
        voice_agent_version_id=str(version.id),
    )

    if not recorded:
        await _record()

    return attempt, session


async def _state(attempt):
    await attempt.arefresh_from_db()
    interaction = await Interaction.objects.aget(pk=attempt.interaction_id)
    return attempt, interaction


@pytest.mark.parametrize("recorded", [True, False])
async def test_worker_and_dialler_share_one_outbound_interaction(
    organisation, contact_centre, recorded
):
    attempt, session = await _dialled_call(
        organisation, contact_centre, recorded=recorded
    )
    attempt, interaction = await _state(attempt)
    assert session.interaction_id == interaction.id
    assert interaction.direction == Interaction.Direction.OUTBOUND
    assert interaction.to_number == CALLEE
    assert await Interaction.objects.acount() == 1
    assert attempt.status == DialAttempt.Status.DIALING


async def test_answered_connects_the_attempt(organisation, contact_centre):
    attempt, session = await _dialled_call(organisation, contact_centre)

    await report_dial_outcome(session=session, attempt_id=attempt.id, status="answered")

    attempt, interaction = await _state(attempt)
    assert attempt.status == DialAttempt.Status.CONNECTED
    assert interaction.status == Interaction.Status.ACTIVE
    assert interaction.answered_at is not None


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        ("busy", DialAttempt.Status.ABANDONED),
        ("no_answer", DialAttempt.Status.ABANDONED),
        ("failed", DialAttempt.Status.FAILED),
    ],
)
async def test_unanswered_closes_the_attempt_once(
    organisation, contact_centre, status, expected
):
    attempt, session = await _dialled_call(organisation, contact_centre)

    for _ in range(2):
        await report_dial_outcome(
            session=session, attempt_id=attempt.id, status=status, sip_status_code=486
        )

    # A late "answered" must not reopen it.
    await report_dial_outcome(session=session, attempt_id=attempt.id, status="answered")

    attempt, interaction = await _state(attempt)
    assert attempt.status == expected
    assert attempt.error_code == status
    assert "486" in attempt.error_message
    assert interaction.status == Interaction.Status.FAILED
    assert interaction.answered_at is None
    session = await VoiceSession.objects.aget(pk=session.pk)
    assert session.status == VoiceSession.Status.ENDED


async def test_one_session_cannot_report_another_attempt(organisation, contact_centre):
    _, session = await _dialled_call(organisation, contact_centre)
    other = await _attempt(organisation)

    with pytest.raises(NotFoundError):
        await report_dial_outcome(
            session=session, attempt_id=other.id, status="answered"
        )

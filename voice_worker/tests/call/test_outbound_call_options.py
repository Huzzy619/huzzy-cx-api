"""An agent's ringing time and SRTP mode reach LiveKit's dial request."""

from unittest.mock import AsyncMock, MagicMock

from livekit.protocol.sip import SIPMediaEncryption

from voice_worker.call import outbound
from voice_worker.config.capabilities import Capabilities

LOCAL = Capabilities(inference_credentials=False, cloud_transport=False)
CALL = {"attempt_id": "att-1", "phone_number": "+2348011111111", "trunk_id": "ST_out"}


async def _dial(**options):
    job = MagicMock()
    job.room.name = "out-att-1"
    job.room.remote_participants = {outbound.CALLEE_IDENTITY: 1}
    job.api.sip.create_sip_participant = AsyncMock()
    job.delete_room = AsyncMock()
    await outbound.place_outbound_call(
        job,
        MagicMock(),
        AsyncMock(),
        voice_session_id="vs-1",
        call=CALL,
        detect_voicemail=False,
        capabilities=LOCAL,
        **options,
    )

    (request,), kwargs = job.api.sip.create_sip_participant.await_args

    return request, kwargs["timeout"]


async def test_ringing_time_and_encryption_are_sent():
    request, timeout = await _dial(ringing_duration=90, media_encryption="Required")
    assert request.ringing_timeout.seconds == 90
    assert request.media_encryption == SIPMediaEncryption.SIP_MEDIA_ENCRYPT_REQUIRE
    assert timeout > 90  # the API request outlasts the ringing


async def test_unset_options_leave_livekit_defaults():
    request, timeout = await _dial()
    assert not request.HasField("ringing_timeout")
    assert request.media_encryption == SIPMediaEncryption.SIP_MEDIA_ENCRYPT_DISABLE
    assert timeout == 60.0


def test_unknown_encryption_is_ignored():
    assert outbound.dial_options(media_encryption="quantum") == {}

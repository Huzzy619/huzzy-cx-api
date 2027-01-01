"""An outbound call shows the number of the line it was placed for."""

from unittest.mock import AsyncMock, MagicMock

from voice_worker.call import outbound
from voice_worker.config.capabilities import Capabilities

LOCAL = Capabilities(inference_credentials=False, cloud_transport=False)


def _job():
    job = MagicMock()
    job.room.name = "out-att-1"
    job.room.remote_participants = {outbound.CALLEE_IDENTITY: 1}
    job.api.sip.create_sip_participant = AsyncMock()
    job.delete_room = AsyncMock()

    return job


async def _dial(call: dict):
    job = _job()
    await outbound.place_outbound_call(
        job,
        MagicMock(),
        AsyncMock(),
        voice_session_id="vs-1",
        call=call,
        detect_voicemail=False,
        capabilities=LOCAL,
    )

    (request,), _ = job.api.sip.create_sip_participant.await_args

    return request


CALL = {"attempt_id": "att-1", "phone_number": "+2348011111111", "trunk_id": "ST_out"}


async def test_the_line_number_is_the_caller_id():
    request = await _dial(CALL | {"from_number": "+2342013370102"})
    assert request.sip_number == "+2342013370102"


async def test_without_a_line_number_livekit_chooses():
    request = await _dial(CALL)
    assert request.sip_number == ""

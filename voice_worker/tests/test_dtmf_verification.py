"""A keypad code from a caller whose number matches no customer.

The platform reports ``not_recognised``: no code was checked, so asking the
caller to type it again only wastes their time.
"""

from unittest.mock import AsyncMock, MagicMock

from voice_worker.jobs.runtime import CallRuntimeState


def _runtime(verify_result):
    client = MagicMock()
    client.verify_identity = AsyncMock(return_value=verify_result)
    session = MagicMock()
    session.generate_reply = AsyncMock()
    return CallRuntimeState(
        voice_session_id="vs-1",
        interaction_id="ix",
        organisation_id="org",
        agent_config=MagicMock(),
        session=session,
        agent=MagicMock(),
        room_options=None,
        max_call_duration=600,
        ambient_sound=None,
        flags=MagicMock(),
        client=client,
        verified_tools=[],
    )


async def test_unrecognised_caller_is_not_asked_to_retype_the_code():
    message = "The number this caller is calling from is not linked to a customer."
    runtime = _runtime({"status": "not_recognised", "message": message})

    await runtime._submit_dtmf("4821")

    instructions = runtime.session.generate_reply.await_args.kwargs["instructions"]
    assert instructions == message
    assert "try again" not in instructions


async def test_wrong_code_still_asks_to_try_again():
    runtime = _runtime({"status": "failed", "attempts_remaining": 2})

    await runtime._submit_dtmf("0000")

    instructions = runtime.session.generate_reply.await_args.kwargs["instructions"]
    assert "try again" in instructions

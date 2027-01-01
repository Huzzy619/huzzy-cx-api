"""What the agent says after a caller types a code on the keypad.

Only a wrong code is worth typing again. For any other refusal the platform's
message says what to offer instead.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from livekit.agents import Agent, AgentSession
from livekit.agents.llm import LLM, ChatChunk, ChoiceDelta, LLMStream

from voice_worker.jobs.voice_call.runtime import CallRuntimeState


def _runtime(verify_result, *, session=None, agent=None):
    client = MagicMock()
    client.verify_identity = AsyncMock(return_value=verify_result)

    if session is None:
        session = MagicMock()
        session.generate_reply = AsyncMock()

    return CallRuntimeState(
        voice_session_id="vs-1",
        interaction_id="ix",
        organisation_id="org",
        agent_config=MagicMock(),
        session=session,
        agent=agent or Agent(instructions="You are Ada."),
        room_options=None,
        max_call_duration=600,
        ambient_sound=None,
        flags=MagicMock(),
        client=client,
        verified_tools=[],
    )


@pytest.mark.parametrize("status", ["not_recognised", "unavailable", "locked_out"])
async def test_caller_is_not_asked_to_retype_a_code_that_cannot_work(status):
    message = "Offer a human colleague."
    runtime = _runtime({"status": status, "message": message})

    await runtime._submit_dtmf("4821")

    instructions = runtime.session.generate_reply.await_args.kwargs["instructions"]
    assert instructions == message
    assert "try again" not in instructions


async def test_wrong_code_still_asks_to_try_again():
    runtime = _runtime({"status": "failed", "attempts_remaining": 2})

    await runtime._submit_dtmf("0000")

    instructions = runtime.session.generate_reply.await_args.kwargs["instructions"]
    assert "try again" in instructions


async def test_typing_the_same_code_again_is_a_new_try():
    runtime = _runtime({"status": "failed", "attempts_remaining": 2})

    await runtime._submit_dtmf("4821")
    await runtime._submit_dtmf("4821")

    first, second = runtime.client.verify_identity.await_args_list
    assert first.kwargs["idempotency_key"] != second.kwargs["idempotency_key"]
    assert "4821" not in first.kwargs["idempotency_key"]


class _RecordingLLM(LLM):
    """Answers "ok" and keeps what each request said, so no real model is used."""

    def __init__(self) -> None:
        super().__init__()
        self.requests: list[str] = []

    def chat(self, *, chat_ctx, tools=None, conn_options=None, **_kwargs):
        self.requests.append(
            "\n".join(message.text_content or "" for message in chat_ctx.messages())
        )
        return _OkStream(
            self, chat_ctx=chat_ctx, tools=tools or [], conn_options=conn_options
        )


class _OkStream(LLMStream):
    async def _run(self) -> None:
        self._event_ch.send_nowait(
            ChatChunk(id="1", delta=ChoiceDelta(role="assistant", content="ok"))
        )


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        ({"status": "verified"}, "code was accepted"),
        ({"status": "failed"}, "it is wrong"),
        ({"status": "unavailable", "message": "Offer a colleague."}, "a colleague"),
    ],
)
async def test_agent_remembers_the_result_when_the_caller_talks_over_the_reply(
    result, expected
):
    model = _RecordingLLM()
    agent = Agent(instructions="You are Ada.")

    async with AgentSession(llm=model) as session:
        await session.start(agent)
        runtime = _runtime(result, session=session, agent=agent)
        runtime.context = MagicMock()

        with (
            patch("voice_worker.jobs.voice_call.runtime.apply_scope", AsyncMock()),
            # The caller speaks first, so the reply is cancelled unheard.
            patch.object(session, "generate_reply", AsyncMock()),
        ):
            await runtime._submit_dtmf("4821")

        await session.run(user_input="Did it go through?")

    assert expected in model.requests[-1]
    # Agent memory only: the customer transcript comes from the session history.
    assert all(
        expected not in (m.text_content or "") for m in session.history.messages()
    )


def test_the_last_wrong_code_does_not_ask_for_another():
    from voice_worker.jobs.voice_call.runtime import _wrong_code_note

    assert "1 try left" in _wrong_code_note(1)
    assert "try again" in _wrong_code_note(2)
    assert "try again" not in _wrong_code_note(0)
    assert "Do not ask for a code again" in _wrong_code_note(0)


async def test_the_background_is_remembered_once_the_keypad_code_is_accepted():
    runtime = _runtime({"status": "verified", "background": "# Background: a card"})
    runtime.context = MagicMock()
    runtime._remember = AsyncMock()

    with patch("voice_worker.jobs.voice_call.runtime.apply_scope", AsyncMock()):
        await runtime._submit_dtmf("4821")

    notes = [call.args[0] for call in runtime._remember.await_args_list]
    assert notes[0] == "# Background: a card"
    # It is background: the reply itself is not asked to mention it.
    reply = runtime.session.generate_reply.await_args.kwargs["instructions"]
    assert "Background" not in reply

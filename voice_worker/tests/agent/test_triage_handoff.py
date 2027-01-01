"""The automatic handover check when somebody is, or nobody is, free."""

from unittest.mock import AsyncMock, MagicMock

from livekit.agents import Agent, ChatContext

from voice_worker.config.schemas import AgentConfig
from voice_worker.jobs.voice_call.runtime import HANDOFF_RETRY_SECONDS, CallRuntimeState


def _runtime(outcome):
    client = MagicMock()
    client.triage = AsyncMock(return_value={"route": "handoff", "confidence": 0.9})
    client.request_handoff = AsyncMock(return_value={"status": outcome})
    session = MagicMock()
    session.say = AsyncMock()
    context = MagicMock()
    context.handoff.reserved = False

    return CallRuntimeState(
        voice_session_id="vs-1",
        interaction_id="ix",
        organisation_id="org",
        agent_config=AgentConfig(),
        session=session,
        agent=Agent(instructions="You are Ada."),
        room_options=None,
        max_call_duration=600,
        ambient_sound=None,
        flags=MagicMock(),
        client=client,
        verified_tools=[],
        context=context,
    )


async def test_nobody_free_leaves_the_agent_talking_and_the_checks_running():
    runtime = _runtime("OVERFLOW")

    await runtime._triage_transcript("My card was stolen")
    await runtime._triage_transcript("Give me a human being")

    assert runtime.client.triage.await_count == 2
    runtime.session.interrupt.assert_not_called()
    runtime.session.say.assert_not_awaited()
    notes = [m.text_content for m in runtime.agent.chat_ctx.messages()]
    assert len(notes) == 1 and "no one is free" in notes[0]


async def test_nobody_free_is_tried_again_only_after_a_pause():
    runtime = _runtime("OVERFLOW")

    await runtime._triage_transcript("My card was stolen")
    await runtime._triage_transcript("Give me a human being")
    assert runtime.client.request_handoff.await_count == 1

    runtime.handoff_retry_at -= HANDOFF_RETRY_SECONDS
    await runtime._triage_transcript("I said a human being")
    assert runtime.client.request_handoff.await_count == 2


async def test_a_reserved_person_stops_the_checks():
    runtime = _runtime("AGENT_RESERVED")

    await runtime._triage_transcript("Give me a human being")
    await runtime._triage_transcript("Hello?")

    assert runtime.client.triage.await_count == 1
    runtime.session.interrupt.assert_called_once()
    runtime.session.say.assert_awaited_once()
    assert runtime.context.handoff.reserved is True


async def test_the_check_reads_what_was_said_just_before():
    runtime = _runtime("OVERFLOW")
    said = ChatContext()
    said.add_message(role="assistant", content="Shall I put you through to a person?")
    said.add_message(role="user", content="Yes please")
    runtime.session.history = said

    await runtime._triage_transcript("Yes please")

    sent = runtime.client.triage.await_args.kwargs
    assert sent["transcript"] == "Yes please"
    assert sent["history"] == "Agent: Shall I put you through to a person?"

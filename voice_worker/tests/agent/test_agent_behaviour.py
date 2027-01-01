"""Silence, the handoff line, and integration tools."""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from voice_worker.builders.context import HandoffState, VoiceAgentContext
from voice_worker.builders.tools.functions import FunctionToolsBuilder
from voice_worker.builders.utils import resolve_user_away_timeout
from voice_worker.call.silence import SilenceMonitor, build_silence_monitor
from voice_worker.call.triage import BRIDGE_LINE, apply_handoff_decision, bridge_line
from voice_worker.config.schemas import (
    AgentConfig,
    CallConfig,
    EscalationConfig,
    SpeechConfig,
)

# --- silence ----------------------------------------------------------------


def _config(*, interval=None, end_after=None):
    return AgentConfig(
        speech_config=SpeechConfig(silence_reminder_interval=interval)
        if interval
        else None,
        call_config=CallConfig(end_call_after_silence=end_after),
    )


@pytest.mark.parametrize(
    ("config", "timeout"),
    [
        (_config(interval=5, end_after=20), 5.0),
        (_config(interval=8), 8.0),
        (_config(end_after=30), 30.0),
        (AgentConfig(), None),
    ],
)
def test_away_timeout_is_the_reminder_interval(config, timeout):
    assert resolve_user_away_timeout(config) == timeout


async def _run_silence(*, interval, end_after, blocked=lambda: False):
    events: list[str] = []

    async def _sleep(seconds):
        events.append(f"wait {seconds:g}")
        await asyncio.sleep(0)

    async def _remind():
        events.append("remind")

    async def _hang_up():
        events.append("hang up")

    monitor = SilenceMonitor(
        interval=interval,
        end_after=end_after,
        remind=_remind,
        hang_up=_hang_up,
        is_paused=blocked,
        sleep=_sleep,
    )

    monitor.on_user_state("away")
    await monitor.wait()

    return events


async def test_reminds_until_the_silence_limit_then_hangs_up():
    assert await _run_silence(interval=5, end_after=15) == [
        "remind",
        "wait 5",
        "remind",
        "wait 5",
        "hang up",
    ]


async def test_without_a_limit_it_reminds_twice_and_stays_on():
    assert await _run_silence(interval=5, end_after=None) == [
        "remind",
        "wait 5",
        "remind",
        "wait 5",
    ]


async def test_limit_without_reminders_hangs_up_at_once():
    assert await _run_silence(interval=None, end_after=30) == ["hang up"]


async def test_a_caller_waiting_for_a_human_is_left_alone():
    assert await _run_silence(interval=5, end_after=10, blocked=lambda: True) == []


async def test_speaking_again_cancels_the_countdown():
    hang_up = AsyncMock()
    monitor = SilenceMonitor(
        interval=5,
        end_after=10,
        remind=AsyncMock(),
        hang_up=hang_up,
        is_paused=lambda: False,
        sleep=lambda _seconds: asyncio.sleep(10),
    )

    monitor.on_user_state("away")
    await asyncio.sleep(0)
    monitor.on_user_state("speaking")
    await monitor.wait()
    hang_up.assert_not_awaited()


def test_no_monitor_without_silence_settings():
    assert build_silence_monitor(AgentConfig(), AsyncMock(), AsyncMock(), bool) is None


# --- handoff line -----------------------------------------------------------


def test_configured_handoff_message_is_used():
    config = AgentConfig(
        escalation_config=EscalationConfig(handoff_message="One moment, please.")
    )
    assert bridge_line(config) == "One moment, please."
    assert bridge_line(AgentConfig()) == BRIDGE_LINE


async def test_triage_handoff_speaks_the_given_line():
    spoken: list[str] = []

    async def _speak(text):
        spoken.append(text)

    done = await apply_handoff_decision(
        route="handoff",
        confidence=0.9,
        interrupt=lambda: None,
        speak=_speak,
        handoff=AsyncMock(return_value={"status": "AGENT_RESERVED"}),
        line="One moment, please.",
    )

    assert done and spoken == ["One moment, please."]


def _context(**extra):
    return VoiceAgentContext(
        organisation_id="org",
        voice_session_id="vs-1",
        interaction_id="ix",
        client=AsyncMock(),
        **extra,
    )


async def test_reserving_a_human_through_the_tool_pauses_silence_handling():
    context = _context(config=AgentConfig(tools=["request_human_handoff"]))
    context.client.request_handoff.return_value = {"status": "AGENT_RESERVED"}
    (tool,) = FunctionToolsBuilder(context).build()
    run_context = MagicMock()
    run_context.session.say = AsyncMock()

    await tool(run_context, reason="wants a person")

    assert context.handoff.reserved is True
    assert isinstance(context.handoff, HandoffState)


# --- integration tools ------------------------------------------------------

_SCHEMA = {
    "type": "object",
    "properties": {"reference": {"type": "string"}},
    "required": ["reference"],
}


def _integration_context(specs):
    return _context(
        config=AgentConfig(
            tools=["getTransaction"], integration_tools=["getTransaction"]
        ),
        integration_tool_specs=specs,
    )


async def test_model_sees_each_tools_own_schema_and_calls_are_forwarded():
    context = _integration_context(
        [
            {
                "name": "getTransaction",
                "description": "Look up one transaction.",
                "parameters": _SCHEMA,
            }
        ]
    )

    (tool,) = FunctionToolsBuilder(context).build()

    schema = tool.info.raw_schema
    assert schema["name"] == "getTransaction"
    assert schema["description"] == "Look up one transaction."
    assert schema["parameters"] == _SCHEMA

    await tool(raw_arguments={"reference": "TX1"}, context=MagicMock())

    sent = context.client.run_voice_tool.await_args.kwargs
    assert sent["tool_name"] == "getTransaction"
    assert sent["payload"] == {"reference": "TX1"}


def test_a_tool_the_platform_did_not_describe_is_not_offered():
    assert FunctionToolsBuilder(_integration_context([])).build() == []

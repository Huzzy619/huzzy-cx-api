"""Ending the call speaks a short goodbye, not a recap, before hanging up.

LiveKit's own end_call description says "don't generate any other text", and
with only "say goodbye to the user" as the tool output the model replied with
nothing, so callers heard silence and then the line dropped. Asking for a recap
there went too far the other way: callers who had said bye were kept on the line.
"""

from unittest.mock import AsyncMock

from livekit.agents.beta.tools.end_call import EndCallTool

from voice_worker.builders.context import VoiceAgentContext
from voice_worker.builders.tools.functions import (
    END_CALL_CLOSING,
    END_CALL_EXTRA_DESCRIPTION,
    FunctionToolsBuilder,
)
from voice_worker.config.schemas import AgentConfig


def _end_call_tool(channel=""):
    ctx = VoiceAgentContext(
        organisation_id="org",
        voice_session_id="vs-1",
        interaction_id="ix",
        config=AgentConfig(system_prompt="Help.", tools=["end_interaction"]),
        client=AsyncMock(),
        channel=channel,
    )

    tools = FunctionToolsBuilder(ctx, allowed=["end_interaction"]).build()
    return next(t for t in tools if isinstance(t, EndCallTool))


def test_end_call_tells_the_model_to_speak_its_closing():
    tool = _end_call_tool()
    description = tool.tools[0].info.description

    assert END_CALL_EXTRA_DESCRIPTION in description
    assert "without a recap" in END_CALL_EXTRA_DESCRIPTION
    assert tool._end_instructions == END_CALL_CLOSING
    assert "goodbye" in END_CALL_CLOSING
    assert "Do not recap" in END_CALL_CLOSING


def test_whatsapp_calls_get_the_same_closing():
    tool = _end_call_tool(channel="whatsapp")

    assert END_CALL_EXTRA_DESCRIPTION in tool.tools[0].info.description
    assert tool._end_instructions == END_CALL_CLOSING

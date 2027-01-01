"""The transcript comes out of the report LiveKit Agents actually produces."""

import pytest

from apps.interactions.services.transcripts.artifacts import (
    history_from_session_report,
    lines_from_history,
)

pytestmark = pytest.mark.unit


def _message(role, text):
    return {"type": "message", "role": role, "content": [text]}


# The shape of `SessionReport.to_dict()` in livekit-agents 1.9.0, as recorded
# from a real call.
REPORT = {
    "sdk_version": "1.9.0",
    "chat_history": {
        "items": [
            {"type": "agent_handoff", "new_agent_id": "kora"},
            {"type": "agent_config_update", "instructions": "secret prompt"},
            _message("assistant", "Hello, how can I help?"),
            _message("user", "I want a person."),
            {
                "type": "function_call",
                "name": "request_human_handoff",
                "arguments": '{"reason": "asked"}',
            },
            {"type": "function_call_output", "output": "reserved"},
            _message("assistant", "One moment."),
        ]
    },
}


def test_spoken_turns_become_transcript_lines():
    assert lines_from_history(history_from_session_report(REPORT)) == [
        "assistant: Hello, how can I help?",
        "user: I want a person.",
        "assistant: One moment.",
    ]


def test_flat_list_reports_still_parse():
    report = {"history": [{"role": "user", "text": "hi"}]}
    assert lines_from_history(history_from_session_report(report)) == ["user: hi"]


@pytest.mark.parametrize(
    "report", [None, {}, {"chat_history": {}}, {"chat_history": {"items": None}}]
)
def test_a_report_without_turns_is_empty(report):
    assert history_from_session_report(report) == []

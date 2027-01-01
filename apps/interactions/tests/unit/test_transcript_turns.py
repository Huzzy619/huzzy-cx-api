"""The transcript is shown as turns: who spoke, what they said, and when."""

import pytest

from apps.interactions.services.transcripts.artifacts import turns_from_payload

pytestmark = pytest.mark.unit

START = 1_000.0


def _said(role, text, started=None, created=None, interrupted=False):
    item = {
        "type": "message",
        "role": role,
        "content": [text],
        "interrupted": interrupted,
        "created_at": created if created is not None else (started or START),
    }

    if started is not None:
        item["metrics"] = {"started_speaking_at": started}

    return item


def _turn(role, text, at, interrupted=False):
    return {"role": role, "text": text, "at_seconds": at, "interrupted": interrupted}


def test_turns_come_from_history_with_seconds_into_the_call():
    payload = {
        "history": [
            {"type": "agent_config_update", "instructions": "secret prompt"},
            _said("assistant", "Hello.", started=START + 2.4),
            _said("user", "Balance please.", started=START + 9.1),
            {"type": "function_call", "name": "getAccountSummary", "arguments": "{}"},
            {"type": "function_call_output", "output": "{}"},
            _said("assistant", "One moment.", created=START + 12.0, interrupted=True),
        ]
    }

    assert turns_from_payload(payload, origin=START) == [
        _turn("assistant", "Hello.", 2.4),
        _turn("user", "Balance please.", 9.1),
        _turn("assistant", "One moment.", 12.0, interrupted=True),
    ]


def test_without_a_start_time_turns_have_no_offset():
    payload = {"history": [_said("user", "Hi.", started=START)]}
    assert turns_from_payload(payload, origin=None)[0]["at_seconds"] is None


def test_a_turn_before_the_start_is_clamped_to_zero():
    payload = {"history": [_said("assistant", "Hi.", started=START - 3)]}
    assert turns_from_payload(payload, origin=START)[0]["at_seconds"] == 0.0


def test_text_only_transcripts_fall_back_to_their_lines():
    payload = {"lines": ["assistant: Hello.", "user: Hi: there", "not a turn"]}
    assert turns_from_payload(payload, origin=START) == [
        _turn("assistant", "Hello.", None),
        _turn("user", "Hi: there", None),
    ]


def test_an_empty_payload_has_no_turns():
    assert turns_from_payload({}, origin=START) == []

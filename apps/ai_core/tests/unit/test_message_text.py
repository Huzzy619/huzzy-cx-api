"""A reply that arrives in several parts reads as one text."""

from types import SimpleNamespace

import pytest

from apps.ai_core.chat import message_text

pytestmark = pytest.mark.unit


def _reply(*parts: str):
    return SimpleNamespace(content=[{"type": "text", "text": part} for part in parts])


def test_separate_sentences_do_not_run_together():
    assert message_text(_reply("Checking now.", "It is free.")) == (
        "Checking now. It is free."
    )


def test_a_sentence_split_in_the_middle_stays_whole():
    assert message_text(_reply("It costs 5", ",000 naira")) == "It costs 5,000 naira"

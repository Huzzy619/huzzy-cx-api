"""The lines a summary keeps for the customer's next conversation."""

import pytest

from apps.ai_core.postcall_summary import split_memory


def test_the_lines_are_taken_off_the_paragraph():
    assert split_memory(
        "The customer asked for a card.\n\nTopic: card delivery\n"
        "Memory: Wanted a card. Promised by Friday."
    ) == (
        "The customer asked for a card.",
        "card delivery",
        "Wanted a card. Promised by Friday.",
    )


def test_bold_labels_are_understood():
    assert split_memory("Done.\n**Topic:** card delivery.\n**Memory:** Wanted a card.")[
        1:
    ] == ("card delivery", "Wanted a card.")


def test_long_numbers_are_hidden():
    note = split_memory("Done.\nTopic: payments\nMemory: Paid from 0123456789.")[2]
    assert note == "Paid from [number hidden]."


@pytest.mark.parametrize("topic", ["none", "", "loan of 50000 naira", "x" * 90])
def test_an_unsafe_or_empty_topic_remembers_nothing(topic):
    assert split_memory(f"Done.\nTopic: {topic}\nMemory: Something.") == (
        "Done.",
        "",
        "",
    )


def test_a_summary_without_the_lines_is_kept_whole():
    assert split_memory("Just a paragraph.") == ("Just a paragraph.", "", "")

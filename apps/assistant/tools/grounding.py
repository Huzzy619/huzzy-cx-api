"""Does an answer's every figure come from a tool result? (ASK-ARCH-25)

A deterministic check, no model: every number in the answer must match a
number in this turn's tool results (or the user's question), allowing for the
answer rounding it. Counts the model can see by eye (how many rows a list
has) count as found, and so do small whole numbers, which are mostly words
like "two queues" or "3 steps".
"""

import json
import re
from collections.abc import Iterable
from typing import Any

# Whole numbers up to this are never flagged.
SMALL = 10

_MONTHS = (
    "jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?"
    "|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?"
)
# Dates and times are not figures: drop them before reading numbers.
_DATES = re.compile(
    r"\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)?"
    r"|\b\d{1,2}:\d{2}(?::\d{2})?\b"
    r"|\b\d{1,2}(?:st|nd|rd|th)\b"
    # Written dates: "January 13, 2027", "13 Jan 2027", "Jan 13".
    rf"|\b(?:{_MONTHS})\.?\s+\d{{1,2}}(?:,?\s+\d{{4}})?\b"
    rf"|\b\d{{1,2}}\s+(?:{_MONTHS})\.?(?:,?\s+\d{{4}})?\b",
    re.IGNORECASE,
)
_UUID = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b")
_NUMBER = re.compile(r"(?<![\w.])-?\d[\d,]*(?:\.\d+)?")


def numbers_in(text: str) -> list[str]:
    """The figures in ``text`` as written, without thousands separators."""

    text = _DATES.sub(" ", _UUID.sub(" ", text))
    return [match.group().replace(",", "") for match in _NUMBER.finditer(text)]


def _values(data: Any) -> Iterable[float]:
    """Every number in a tool result: values, numbers inside strings, and the
    length of every list."""

    if isinstance(data, bool):
        return
    if isinstance(data, int | float):
        yield float(data)
    elif isinstance(data, str):
        for number in numbers_in(data):
            yield float(number)
    elif isinstance(data, dict):
        for value in data.values():
            yield from _values(value)
    elif isinstance(data, list):
        yield float(len(data))
        for value in data:
            yield from _values(value)


def _decimals(written: str) -> int:
    return len(written.split(".")[1]) if "." in written else 0


def _matches(written: str, known: Iterable[float]) -> bool:
    value = float(written)
    places = _decimals(written)
    for number in known:
        # The answer may round a figure (87.46 → 87.5 or 87), or turn a
        # fraction into a percentage.
        for candidate in (number, number * 100):
            if round(candidate, places) == value:
                return True

    return False


def ungrounded(answer: str, tool_results: list[str], question: str = "") -> list[str]:
    """The figures in ``answer`` that no tool result or the question contains."""

    known: list[float] = [float(n) for n in numbers_in(question)]
    for content in tool_results:
        try:
            known.extend(_values(json.loads(content)))
        except TypeError, ValueError:
            known.extend(float(n) for n in numbers_in(content))

    missing = []
    for written in numbers_in(answer):
        value = float(written)
        if value.is_integer() and abs(value) <= SMALL:
            continue
        if not _matches(written, known):
            missing.append(written)

    return missing

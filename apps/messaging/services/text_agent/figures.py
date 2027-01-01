"""Catch amounts the agent made up."""

import re

from apps.assistant.tools.grounding import ungrounded
from apps.messaging.services.text_agent.prompt import without_sent_line

_AMOUNT = re.compile(
    r"(?:₦|\$|£|€|\b(?:NGN|USD|GBP|EUR|N)\s?)\s*(?P<before>\d[\d,]*(?:\.\d+)?)"
    r"|(?P<after>\d[\d,]*(?:\.\d+)?)\s*(?:%|percent\b|naira\b|kobo\b|dollars?\b)",
    re.IGNORECASE,
)

REWRITE = (
    "[Automatic check, not from the customer] Your reply has amounts that are not in "
    "any tool result, document, instruction or message: {amounts}. Write the reply "
    "again using only amounts you were given. If you don't have the amount, say so "
    "and offer to pass them to a colleague. Send only the new reply."
)
CANNOT_CONFIRM = (
    "I can't confirm that amount from here. Would you like me to pass you to a "
    "colleague who can check it?"
)


_NAIRA = re.compile(r"\bN(?=\d)")


def _text(content) -> str:
    if isinstance(content, str):
        return without_sent_line(content)
    return " ".join(str(part.get("text") or "") for part in content or [])


def unsupported_amounts(reply: str, history: list[dict]) -> list[str]:
    """Money and percentages in ``reply`` that nothing in the conversation supports.

    ``history`` includes the agent's instructions, which often hold prices.
    """

    amounts = {
        (match["before"] or match["after"]).replace(",", "")
        for match in _AMOUNT.finditer(reply)
    }
    if not amounts:
        return []

    known = [_NAIRA.sub(" ", _text(row.get("content"))) for row in history]
    # Read alone: "N48,250" in a sentence is not seen as a number.
    return [number for number in sorted(amounts) if ungrounded(number, known)]

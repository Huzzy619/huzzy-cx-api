"""A finished conversation as plain text for a model.

Plain lines cost far fewer tokens than the stored events, so the whole
conversation fits and not only how it started.
"""

import json
from typing import Any

MAX_CHARS = 24_000
_EVENT_CHARS = 300


def _line(item: dict[str, Any]) -> str:
    payload = item.get("payload") or {}
    text = payload.get("text") if isinstance(payload, dict) else None
    if text:
        return str(text)

    kind = item.get("event_type") or item.get("event") or "event"

    if not payload:
        return f"[{kind}]"

    return f"[{kind}] {json.dumps(payload, default=str)[:_EVENT_CHARS]}"


def conversation_text(
    timeline: list[dict[str, Any]], *, max_chars: int = MAX_CHARS
) -> str:
    """One line per thing said or done. When it is too long the middle is left
    out: the start says why they called and the end says how it went."""

    text = "\n".join(_line(item) for item in timeline or [])
    if len(text) <= max_chars:
        return text

    start = max_chars // 3
    end = max_chars - start

    return f"{text[:start]}\n[… part of the middle left out …]\n{text[-end:]}"

"""What the model may write into a surface, cleaned (ASK-UI-03).

The model composes an answer's surface with the ``show`` tool: which
candidates to show (by id), a title for each, and an optional note. Numbers
never come from here; they come from the lookups (``select.py``). Everything
the model wrote is treated as untrusted text: unknown ids are dropped, titles
and notes lose markup and control characters and are cut short. If nothing
usable is left, the answer stays text.
"""

import re
import unicodedata
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, Field, TypeAdapter, ValidationError

SHOW_TOOL = "show"
MAX_PARTS = 3
TITLE_LIMIT = 80
NOTE_LIMIT = 300

_TAGS = re.compile(r"<[^>]*>")
_SPACE = re.compile(r"\s+")


class ShowPart(BaseModel):
    candidate: str = Field(
        description="A candidate id from a lookup result, e.g. 'c1'."
    )
    title: str | None = Field(
        None, description="A short title; leave out for the default."
    )


class ShowNote(BaseModel):
    tone: Literal["info", "warning", "limit"]
    text: str


class ShowArgs(BaseModel):
    """Show surfaces built from this answer's lookups."""

    parts: list[ShowPart] = Field(min_length=1, max_length=MAX_PARTS)
    note: ShowNote | None = Field(
        None, description="A short caveat to show with them, e.g. a data limit."
    )


_PARTS = TypeAdapter(list[ShowPart])


def show_tool_schema() -> dict[str, Any]:
    parameters = ShowArgs.model_json_schema()
    parameters.pop("title", None)
    parameters.pop("description", None)

    return {
        "type": "function",
        "function": {
            "name": SHOW_TOOL,
            "description": (
                "Show the user a chart, table or card built from this answer's "
                "lookups. Pick candidate ids listed in the lookup results."
            ),
            "parameters": parameters,
        },
    }


def clean_text(value: Any, limit: int) -> str:
    """Plain text: no markup, no control characters, one line, at most
    ``limit`` characters."""

    if not isinstance(value, str):
        return ""

    text = _TAGS.sub("", value)
    text = "".join(
        char for char in text if unicodedata.category(char)[0] != "C" or char == " "
    )
    text = _SPACE.sub(" ", text).strip()
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"

    return text


@dataclass(frozen=True)
class ShowRequest:
    parts: list[tuple[str, str | None]]  # (candidate id, title or None)
    note: tuple[str, str] | None  # (tone, text)
    dropped: list[str]


def read_show(raw: Any, known: set[str]) -> ShowRequest | None:
    """The usable part of a ``show`` call, or None when nothing is usable.

    Lenient where it is safe: past the first three usable parts, unknown or
    repeated ids, and a malformed note are dropped, not the whole call.
    """

    if not isinstance(raw, dict):
        return None

    try:
        requested = _PARTS.validate_python(raw.get("parts"))
    except ValidationError:
        return None

    parts: list[tuple[str, str | None]] = []
    dropped: list[str] = []
    for part in requested:
        usable = part.candidate in known and all(part.candidate != p for p, _ in parts)
        if not usable or len(parts) == MAX_PARTS:
            dropped.append(part.candidate)
            continue

        parts.append((part.candidate, clean_text(part.title, TITLE_LIMIT) or None))

    if not parts:
        return None

    return ShowRequest(parts=parts, note=_note(raw.get("note")), dropped=dropped)


def _note(raw: Any) -> tuple[str, str] | None:
    try:
        note = ShowNote.model_validate(raw)
    except ValidationError:
        return None

    text = clean_text(note.text, NOTE_LIMIT)
    return (note.tone, text) if text else None

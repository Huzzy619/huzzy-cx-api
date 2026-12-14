"""Request and response shapes for the Ask Kora threads API."""

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from ninja import Schema
from pydantic import Field


class ThreadOut(Schema):
    id: UUID
    title: str
    pinned: bool
    last_message_at: datetime | None
    created_at: datetime


class ThreadPage(Schema):
    items: list[ThreadOut]
    count: int
    page: int
    page_size: int


class ThreadIn(Schema):
    title: str = Field(default="", max_length=200)


class ThreadPatch(Schema):
    title: str | None = Field(default=None, max_length=200)
    pinned: bool | None = None
    archived: bool | None = None


class ProvenanceOut(Schema):
    """One lookup behind an answer. ``id`` is the tool call id that figures
    in the answer's surfaces point at (ASK-UI-05)."""

    id: str
    tool: str
    label: str
    # The date window, when the lookup had one (ISO, end exclusive).
    start: str | None = None
    end: str | None = None
    filters: dict[str, str] = {}
    count: int | None = None
    read_at: str
    excludes_simulations: bool = False
    own_only: bool = False


class ThreadHistoryOut(Schema):
    """The thread as AG-UI messages (camelCase JSON) for ``agent.setMessages``,
    and the interrupt it waits on, if any (a plan to approve)."""

    messages: list[dict[str, Any]]
    interrupt: Any | None = None
    # The page each user message was sent from, by message id.
    contexts: dict[str, str] = {}
    # What was looked up to answer each user message, by message id, for
    # "How I got this" (ASK-UX-30).
    provenance: dict[str, list[ProvenanceOut]] = {}


class StopOut(Schema):
    stopping: bool


class SuggestionsOut(Schema):
    page: str
    starters: list[str]
    follow_ups: list[str]


class FeedbackIn(Schema):
    rating: Literal["up", "down"]
    reason: Literal["wrong_numbers", "not_what_i_asked", "too_slow", "other"] | None = (
        None
    )
    comment: str = Field(default="", max_length=1000)


class FeedbackOut(Schema):
    message_id: str
    rating: str
    reason: str

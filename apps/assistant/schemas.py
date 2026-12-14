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


class ThreadHistoryOut(Schema):
    """The thread as AG-UI messages (camelCase JSON) for ``agent.setMessages``,
    and the interrupt it waits on, if any (a plan to approve)."""

    messages: list[dict[str, Any]]
    interrupt: Any | None = None
    # The page each user message was sent from, by message id.
    contexts: dict[str, str] = {}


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

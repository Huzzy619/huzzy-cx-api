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


# Action plans (AK07) ------------------------------------------------------------


class PlanFieldOut(Schema):
    """An argument the user may change, and how to edit it."""

    name: str
    label: str
    type: Literal["text", "longtext", "datetime"]
    value: Any = None


class PlanStepOut(Schema):
    index: int
    tool: str
    label: str
    description: str
    before: str
    after: str
    risk: str
    included: bool
    status: str
    blocked_reason: str
    error_text: str
    depends_on: list[int]
    editable: list[PlanFieldOut]
    # Roles a high-risk step waits for (AK08).
    waiting_for: list[str] = []
    undoable: bool = False
    irreversible: bool = False
    # "Until 15:00": when the change reverts by itself.
    revert_at: datetime | None = None
    reverted: bool = False


class PlanOut(Schema):
    id: UUID
    thread_id: UUID
    source_call_id: str
    title: str
    rationale: str
    status: str
    revision: int
    created_at: datetime
    expires_at: datetime
    expired: bool
    finished_at: datetime | None
    # chat, undo or retry; undo and retry plans name the plan they follow.
    origin: str = "chat"
    source_plan_id: UUID | None = None
    # The user confirms it's them before approving (ASK-PLAN-24).
    needs_step_up: bool = False
    can_retry: bool = False
    can_undo: bool = False
    steps: list[PlanStepOut]


class PlanPage(Schema):
    items: list[PlanOut]
    count: int


class PlanStepPatch(Schema):
    revision: int
    included: bool | None = None
    # New values for the step's editable fields only.
    changes: dict[str, Any] | None = None


class PlanRevisionIn(Schema):
    revision: int


class PlanStepUpIn(Schema):
    """The web's proof: the user's password. The phone sends its step-up
    token in the step-up header instead."""

    password: str = ""


class PlanStepUpOut(Schema):
    method: str
    expires_in: int


class AssistantSettingsOut(Schema):
    writes_enabled: bool
    write_roles: list[str]


class AssistantSettingsPatch(Schema):
    writes_enabled: bool | None = None
    write_roles: list[str] | None = None


class PlanWorkIn(Schema):
    """The plan workflow's calls (internal)."""

    organisation_id: UUID
    plan_id: UUID
    index: int | None = None


class SavedAnswerIn(Schema):
    """Save an answer to Reports (AK09)."""

    message_id: str = Field(max_length=128)
    title: str = Field("", max_length=200)
    visibility: Literal["private", "organisation"] = "private"


class SavedAnswerOut(Schema):
    id: UUID
    title: str
    question: str
    visibility: str
    created_by: str
    # The signed-in user saved it, so may remove it.
    mine: bool
    # How many tables, charts and cards it shows.
    pieces: int
    created_at: datetime
    last_opened_at: datetime | None = None


class SavedAnswerList(Schema):
    items: list[SavedAnswerOut]


class SavedAnswerRunOut(SavedAnswerOut):
    """A saved answer run again just now: its surface, as A2UI operations,
    built from fresh data as the viewer. ``skipped`` pieces couldn't be
    built (the lookup failed, or now has nothing that fits)."""

    a2ui: list[dict[str, Any]] | None = None
    skipped: int = 0
    ran_at: datetime | None = None


class AskKoraDayOut(Schema):
    day: str
    credits: int


class AskKoraUsageOut(Schema):
    """Ask Kora credits for each of the last ``days`` days (AK09)."""

    days: list[AskKoraDayOut]
    total: int

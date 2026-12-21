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


class PlanStepDetailOut(Schema):
    label: str
    value: str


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
    # Everything the step will set, labelled, for "View plan".
    details: list[PlanStepDetailOut] = []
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
    voice_enabled: bool = True
    force_own_speech: bool = False
    allow_sharing: bool = True
    confirm_shared_with_plan: bool = False


class AssistantSettingsPatch(Schema):
    writes_enabled: bool | None = None
    write_roles: list[str] | None = None
    voice_enabled: bool | None = None
    force_own_speech: bool | None = None
    allow_sharing: bool | None = None
    confirm_shared_with_plan: bool | None = None


class VoiceSessionIn(Schema):
    """Start Ask Kora voice mode or dictation (AK15)."""

    mode: Literal["assistant", "dictation"]
    thread_id: UUID | None = None
    language: str | None = Field(None, max_length=16)


class VoiceChoiceOut(Schema):
    """One voice a person can pick (AK22)."""

    id: str
    name: str
    character: str


class VoiceUserSettingsOut(Schema):
    """One person's voice choices. The welcome is shown until it is seen."""

    voice_id: str
    captions_on: bool
    welcome_seen: bool


class VoiceUserSettingsPatch(Schema):
    voice_id: str | None = Field(None, max_length=40)
    captions_on: bool | None = None
    # True once the person has pressed OK on the welcome; False replays it.
    welcome_seen: bool | None = None


class VoiceGreetingIn(Schema):
    thread_id: UUID | None = None


class VoiceGreetingOut(Schema):
    text: str
    # True when the thread already had messages and the line refers to them.
    continues: bool


class SpokenDecisionIn(Schema):
    """What the user said after Kora read a plan out (AK17)."""

    utterance: str = Field(max_length=300)
    revision: int
    # A camera or screen frame is attached to this turn (AK19, ASK-VOICE-44).
    frame_attached: bool = False


class SpokenDecisionOut(Schema):
    decision: Literal["approve", "reject", "other"]
    # True only when a spoken yes can approve this plan.
    spoken_allowed: bool
    # Why a tap is needed, in words Kora can say.
    reason: str = ""


class VoiceSessionEndOut(Schema):
    seconds: int
    credits: int


class VoiceSessionOut(Schema):
    url: str
    token: str
    room: str
    expires_at: datetime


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


# --- Daily insights (AK10) ---------------------------------------------------

InsightKind = Literal[
    "metric_shift",
    "reason_spike",
    "version_regression",
    "queue_health",
    "cost_trend",
    "campaign_health",
    "best_day",
]
AudienceRole = Literal["owner", "admin", "supervisor", "qa", "finance"]


class InsightKindOut(Schema):
    key: str
    label: str


class InsightNoteOut(Schema):
    kind: str
    label: str
    steps: int
    note: str
    changed_on: str | None = None


class InsightDeliveryIn(Schema):
    inbox: list[AudienceRole] = Field(default_factory=list)
    email: list[AudienceRole] = Field(default_factory=list)
    push: list[AudienceRole] = Field(default_factory=list)


class InsightConfigIn(Schema):
    enabled: bool
    run_at_local: str = Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    timezone: str = Field(default="", max_length=64)
    days: Literal["all", "weekdays"] = "all"
    focus: list[InsightKind] = Field(default_factory=list)
    channels: list[
        Literal["voice", "whatsapp", "webchat", "instagram", "discord", "tiktok"]
    ] = Field(default_factory=list)
    queue_ids: list[UUID] = Field(default_factory=list, max_length=50)
    sensitivity: Literal["quieter", "balanced", "more"] = "balanced"
    max_items: int = Field(default=6, ge=3, le=10)
    audience_roles: list[AudienceRole] = Field(default_factory=list)
    delivery: InsightDeliveryIn


class InsightConfigOut(Schema):
    enabled: bool
    run_at_local: str
    timezone: str
    organisation_timezone: str
    days: str
    focus: list[str]
    channels: list[str]
    queue_ids: list[str]
    sensitivity: str
    max_items: int
    audience_roles: list[str]
    delivery: dict[str, list[str]]
    kinds: list[InsightKindOut]
    notes: list[InsightNoteOut]
    previews_left: int
    credits_per_day: int


class InsightItemOut(Schema):
    id: str
    rank: int
    kind: str
    severity: str
    positive: bool
    headline: str
    summary: str
    drivers: list[dict[str, Any]]
    actions: list[dict[str, Any]]
    figures: dict[str, Any]
    my_feedback: bool | None = None


class DailyDigestOut(Schema):
    # off: insights are switched off; none: no digest for that day yet.
    state: Literal["off", "none", "pending", "running", "ready", "failed", "skipped"]
    date: str | None = None
    preview: bool = False
    window_from: datetime | None = None
    window_to: datetime | None = None
    headline: str = ""
    explained: bool = True
    generated_at: datetime | None = None
    last_ready_date: str | None = None
    run_at_local: str | None = None
    can_configure: bool = False
    items: list[InsightItemOut] = Field(default_factory=list)


class InsightFeedbackIn(Schema):
    useful: bool
    reason: Literal["", "not_useful", "wrong", "already_knew", "not_my_area"] = ""


class InsightWorkIn(Schema):
    """The daily insights workflow's calls (internal)."""

    organisation_id: UUID
    date: str
    force: bool = False


# --- Memory (AK11) -----------------------------------------------------------


class MemoryRefOut(Schema):
    type: str
    id: str
    label: str = ""


class MemoryOut(Schema):
    id: str
    kind: str
    text: str
    refs: list[MemoryRefOut]
    expires_at: datetime
    created_at: datetime
    last_used_at: datetime | None = None


class MemoryList(Schema):
    items: list[MemoryOut]


class MemoryPatchIn(Schema):
    text: str | None = Field(default=None, min_length=3, max_length=300)
    renew: bool = False


class ScreenDecisionIn(Schema):
    """What the user said while the app asked "Save these changes?" (AK21)."""

    utterance: str = Field(max_length=300)
    # What the app asked, in a few words, so the judge knows what "yes" answers.
    summary: str = Field(default="", max_length=200)
    # A camera or screen frame is attached to this turn (ASK-VOICE-44).
    frame_attached: bool = False


class ScreenDecisionOut(Schema):
    decision: Literal["approve", "reject", "other"]
    # True only when a spoken or typed yes may confirm the save.
    allowed: bool
    reason: str = ""


class ScreenActionIn(Schema):
    """One save, handover or undo Kora made on a screen, for the audit log."""

    kind: Literal["click", "form"]
    # The declared control or form, e.g. "organisation".
    target: str = Field(min_length=1, max_length=80)
    tier: Literal["own", "shared", "never"]
    outcome: Literal["saved", "failed", "undone", "declined", "handed_over"]
    # The registry page key, e.g. "settings_organisation".
    page: str = Field(default="", max_length=80)


class ScreenActionOut(Schema):
    recorded: bool

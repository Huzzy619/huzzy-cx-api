"""Agent presence and workspace request/response schemas."""

from datetime import datetime
from typing import Literal

from ninja import Schema
from pydantic import Field


class PresenceStatusInput(Schema):
    status: str
    ttl_seconds: int | None = Field(default=None, ge=10, le=600)


class RingSurfaceOut(Schema):
    """A device where offers ring for this agent (MOB-BE-40)."""

    id: str
    kind: Literal["web", "mobile"]
    platform: str
    name: str
    push: bool
    current: bool


class PresenceRead(Schema):
    status: str
    active_interactions: int
    within_capacity: bool
    ttl_seconds: int
    surfaces: list[RingSurfaceOut] = []


class PresenceInput(Schema):
    ttl_seconds: int = 30


class RejectInput(Schema):
    reason: str = ""


class WrapUpInput(Schema):
    code: str
    notes: str = ""


InterventionMode = Literal["monitor", "whisper", "barge", "takeover"]


class InterventionInput(Schema):
    """Supervisor intervention mode (S26): monitor | whisper | barge | takeover."""

    mode: str


class TakeoverOut(Schema):
    """A digital conversation now owned by the supervisor (M09)."""

    interaction_id: str
    assignment_id: str


class ModeChangeOut(Schema):
    mode: InterventionMode
    at: str


class InterventionOut(Schema):
    """One intervention; start also returns the details to join the call (MOB-BE-50)."""

    id: str
    interaction_id: str
    mode: InterventionMode
    mode_history: list[ModeChangeOut]
    room_name: str
    identity: str
    agent_name: str
    started_at: str | None
    ended_at: str | None
    ended_reason: str
    # Only when starting: join the room with these.
    token: str | None = None
    media_url: str | None = None
    # False in Monitor: the supervisor may not publish a microphone.
    can_publish: bool | None = None
    # What the media server enforced (audit); absent when it wasn't asked.
    enforced: dict | None = None


class FloorKpisOut(Schema):
    waiting: int
    oldest_wait_seconds: int | None
    service_level: int | None
    abandoned_today: int
    ai_live: int
    people_live: int


class FloorQueueOut(Schema):
    id: str
    name: str
    waiting: int
    oldest_wait_seconds: int | None
    target_wait_seconds: int
    service_level: int | None
    abandoned_today: int


class FloorLiveOut(Schema):
    interaction_id: str
    customer: str | None
    queue: str | None
    channel: str
    status: str
    started_at: str | None
    handled_by: Literal["person", "waiting", "ai"]
    agent_name: str | None
    is_simulation: bool


class FloorPersonOut(Schema):
    agent_id: str
    name: str
    presence: str
    active_interactions: int


class FloorMetricsOut(Schema):
    """The live ``queue.metrics`` frame carries exactly this (M09)."""

    kpis: FloorKpisOut
    queues: list[FloorQueueOut]
    live: list[FloorLiveOut]
    generated_at: str


class FloorOut(FloorMetricsOut):
    people: list[FloorPersonOut]


# --- Desk (MOB-BE-42): typed so web and mobile share generated types ---------------


class OfferOut(Schema):
    id: str
    interaction_id: str
    channel: str = ""
    status: str
    queue_id: str | None = None
    from_number: str | None = None
    customer_ref: str | None = None
    is_simulation: bool = False
    created_at: datetime
    expires_at: str
    handoff_reason: str | None = None
    summary_line: str | None = None
    verification_state: str


class AcceptOut(Schema):
    assignment_id: str
    interaction_id: str
    room_name: str
    token: str
    media_url: str
    can_publish: bool
    assistant_removed: bool


class RejectOut(Schema):
    assignment_id: str
    status: str


class ScreenPopTool(Schema):
    tool_name: str
    status: str
    summary: dict | list | str | None = None


class ScreenPopRecent(Schema):
    id: str
    channel: str
    status: str
    disposition_code: str | None = None
    started_at: str | None = None


class ScreenPopOut(Schema):
    interaction_id: str
    status: str
    verification_state: str
    handoff_reason: str | None = None
    from_number: str | None = None
    customer_ref: str | None = None
    customer_verified: bool
    queue_id: str | None = None
    room_name: str = ""
    recent_interactions: list[ScreenPopRecent] = []
    tools: list[ScreenPopTool] = []
    decision_trace: list[dict] = []


class DispositionOut(Schema):
    code: str
    label: str
    counts_as_resolved: bool


class WrapUpOut(Schema):
    interaction_id: str
    status: str


class DeskAttachmentOut(Schema):
    id: str
    kind: Literal["image", "document", "audio", "video", "file"]
    mime_type: str
    size_bytes: int
    filename: str = ""


class DeskMessageOut(Schema):
    id: str
    direction: str
    body: str
    # What the customer said in a voice note, once it has been turned into text.
    transcript: str = ""
    status: str
    created_at: str | None = None
    attachments: list[DeskAttachmentOut] = []
    error: str | None = None


class DeskTemplateOut(Schema):
    id: str
    name: str
    locale: str


class DeskConversationOut(Schema):
    interaction_id: str
    channel: str
    messaging: bool
    messages: list[DeskMessageOut]
    templates: list[DeskTemplateOut]
    window_applies: bool
    window_open: bool
    window_expires_at: str | None = None


class DeskSendOut(Schema):
    message_id: str
    status: str
    duplicate: bool


class AttachmentUploadOut(Schema):
    """An uploaded file waiting to be sent; pass ``upload_id`` with the message."""

    upload_id: str
    kind: Literal["image", "document"]
    mime_type: str
    size_bytes: int
    filename: str


# --- Calls (M07) -----------------------------------------------------------------


class ActiveCallOut(Schema):
    interaction_id: str
    assignment_id: str
    room_name: str
    status: str
    on_hold: bool
    answered_at: datetime | None = None
    customer_label: str = ""
    queue_name: str = ""
    # Epoch seconds; set while the phone's leg is out of the room.
    rejoin_until: float | None = None


class RejoinOut(Schema):
    interaction_id: str
    assignment_id: str
    room_name: str
    token: str
    media_url: str
    on_hold: bool


class CallStateOut(Schema):
    interaction_id: str
    status: str
    hold_audio: bool = False


# --- Desk channel parity and density (S21) --------------------------------------


class DeskMessageInput(Schema):
    body: str = ""
    template_name: str | None = None
    idempotency_key: str = ""
    # From POST .../attachments; ``body`` becomes the caption.
    upload_id: str | None = None


class AttachmentUrlOut(Schema):
    url: str
    mime_type: str
    expires_in: int


class PreferenceInput(Schema):
    density: Literal["comfortable", "compact"] | None = None

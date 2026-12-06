"""Typed responses for the phone's Home and Reports (M11, MOB-BE-52).

Every block is optional: the API leaves out what the caller's role can't see.
"""

from datetime import datetime
from typing import Literal

from ninja import Schema

# The floor strip is the M09 floor's KPIs, same schema.
from apps.agents.schemas import FloorKpisOut

Period = Literal["today", "7d", "30d"]
Health = Literal["ok", "attention", "down"]


class FleetOut(Schema):
    """What the AI agents did in the period, with the change on the period before."""

    conversations: int
    finished: int
    ai_resolved_rate: float | None = None
    escalated_rate: float | None = None
    abandoned_rate: float | None = None
    avg_handle_seconds: float | None = None
    quality_score: float | None = None
    # Change on the previous period of the same length (points for rates).
    delta: dict[str, float | None] = {}
    # Equal time buckets, oldest first, for sparklines.
    series: dict[str, list[float | None]] = {}


class TopIssueOut(Schema):
    """The one thing the owner should look at first, with where to act on it."""

    kind: str
    title: str
    detail: str = ""
    action_label: str
    # An app route ("/approvals") or a console path opened on the web.
    target: Literal["app", "web"]
    path: str


class ChannelHealthOut(Schema):
    kind: str
    name: str
    health: Health
    detail: str = ""


class CreditsOut(Schema):
    balance: int
    low: bool


class IntegrationOut(Schema):
    id: str
    name: str
    health: Health
    last_checked_at: datetime | None = None
    # The API can re-test this source and the caller may ask it to.
    can_retry: bool = False


class ConfigChangeOut(Schema):
    at: datetime
    actor: str
    summary: str


class WorkspaceOut(Schema):
    """Admin Home: is the workspace set up and working."""

    seats_active: int
    seats_invited: int
    numbers: int
    integrations: list[IntegrationOut] = []
    recent_changes: list[ConfigChangeOut] = []


class HomeOut(Schema):
    period: Period
    timezone: str
    start: datetime
    end: datetime
    top_issue: TopIssueOut | None = None
    fleet: FleetOut | None = None
    floor: FloorKpisOut | None = None
    approvals_pending: int | None = None
    credits: CreditsOut | None = None
    channels: list[ChannelHealthOut] = []
    workspace: WorkspaceOut | None = None


class ReasonOut(Schema):
    key: str
    label: str
    count: int


class ReportsOut(Schema):
    """The five glance cards on Reports (M11)."""

    period: Period
    timezone: str
    start: datetime
    end: datetime
    fleet: FleetOut
    reasons: list[ReasonOut] = []


# --- Widgets (M12) ----------------------------------------------------------------

WidgetKind = Literal["queue", "fleet", "day"]


class WidgetQueueOut(Schema):
    queue_id: str
    queue_name: str
    waiting: int
    oldest_wait_seconds: int | None
    target_wait_seconds: int
    service_level: int | None
    breaching: bool


class WidgetFleetOut(Schema):
    conversations: int
    ai_resolved_rate: float | None
    escalated_rate: float | None
    # None when the person may not see billing.
    credits_balance: int | None
    credits_low: bool | None


class WidgetDayOut(Schema):
    presence: str
    handled_today: int
    open_now: int


class WidgetSummaryOut(Schema):
    kind: WidgetKind
    generated_at: datetime
    queue: WidgetQueueOut | None = None
    fleet: WidgetFleetOut | None = None
    day: WidgetDayOut | None = None

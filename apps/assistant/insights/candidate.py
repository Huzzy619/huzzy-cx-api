"""What a detector finds, and the day it looks at."""

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from apps.common.permissions import Permission

# Detector keys, in the order the settings screen lists them, with the
# permission a viewer needs to see what each finds (ASK-INS §3).
KINDS: dict[str, dict[str, Any]] = {
    "metric_shift": {
        "label": "Changes in key figures",
        "permissions": (Permission.ANALYTICS_READ,),
    },
    "reason_spike": {
        "label": "Escalation reasons rising",
        "permissions": (Permission.ANALYTICS_READ,),
    },
    "version_regression": {
        "label": "AI agent versions doing worse",
        "permissions": (Permission.ANALYTICS_READ, Permission.VOICE_AGENTS_READ),
    },
    "queue_health": {
        "label": "Queues: abandonment and peaks",
        "permissions": (Permission.ANALYTICS_READ, Permission.ROUTING_READ),
    },
    "cost_trend": {
        "label": "Credit spending",
        "permissions": (Permission.BILLING_READ,),
    },
    "campaign_health": {
        "label": "Outbound campaigns",
        "permissions": (Permission.CAMPAIGNS_READ,),
    },
    "best_day": {
        "label": "Good news",
        "permissions": (Permission.ANALYTICS_READ,),
    },
}

# Robust z needed to report a change, by sensitivity (ASK-DI-11).
SENSITIVITY_Z = {"quieter": 3.5, "balanced": 2.5, "more": 2.0}
# Each feedback step moves a detector's threshold by this much (ASK-DI-40).
STEP_Z = 0.5
# Fewer conversations than this in a slice is too few to call a change.
MIN_VOLUME = 30


@dataclass(frozen=True)
class Window:
    """The day a digest covers, and how strict to be."""

    organisation_id: str
    day: date
    frm: datetime
    to: datetime
    zone: str
    sensitivity: str = "balanced"
    adjustments: dict[str, Any] = field(default_factory=dict)
    channels: tuple[str, ...] = ()
    queue_ids: tuple[str, ...] = ()

    def threshold(self, kind: str) -> float:
        steps = int((self.adjustments.get(kind) or {}).get("steps", 0))
        return SENSITIVITY_Z.get(self.sensitivity, 2.5) + steps * STEP_Z

    def flags(self) -> dict[str, Any]:
        """Filters for ``metrics`` when the digest is scoped to one channel
        or queue (several: the first; v1 keeps it simple)."""

        flags: dict[str, Any] = {}

        if len(self.channels) == 1:
            flags["channel"] = self.channels[0]
        if len(self.queue_ids) == 1:
            flags["queue_id"] = self.queue_ids[0]

        return flags


@dataclass
class Candidate:
    """A finding, before ranking. The texts are the plain version a card
    shows when no model explains it; ``figures`` and ``drivers`` are what a
    model may use, and every number it writes must come from them."""

    kind: str
    key: str
    severity: str  # high, medium, info: from rules, never from the model
    headline: str
    summary: str
    figures: dict[str, Any]
    drivers: list[dict[str, Any]] = field(default_factory=list)
    actions: list[dict[str, Any]] = field(default_factory=list)
    positive: bool = False
    # Conversations or credits affected, for ranking.
    impact: float = 0.0
    z: float = 0.0

    @property
    def fingerprint(self) -> str:
        return f"{self.kind}:{self.key}"

    @property
    def permissions(self) -> list[str]:
        return list(KINDS[self.kind]["permissions"])

"""Public webhook event catalog and the outbox-to-public mapping.

Internal outbox event types are an implementation detail. Only the types listed
here are ever delivered to customer endpoints, and each is given a stable public
name that survives internal renames.
"""

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class WebhookEventType:
    name: str
    group: str
    description: str


PUBLIC_EVENT_TYPES: tuple[WebhookEventType, ...] = (
    WebhookEventType(
        "interaction.completed",
        "interaction",
        "An interaction finished and was wrapped up.",
    ),
    WebhookEventType(
        "interaction.escalated",
        "interaction",
        "An interaction was escalated to a human agent or supervisor.",
    ),
    WebhookEventType(
        "interaction.ai_enrichment_completed",
        "interaction",
        "Post-call AI enrichment finished (summary/disposition draft ready).",
    ),
    WebhookEventType("campaign.created", "campaign", "A campaign was created."),
    WebhookEventType("campaign.approved", "campaign", "A campaign was approved."),
    WebhookEventType("campaign.scheduled", "campaign", "A campaign was scheduled."),
    WebhookEventType("campaign.started", "campaign", "A campaign started dialling."),
    WebhookEventType("campaign.paused", "campaign", "A campaign was paused."),
    WebhookEventType("campaign.resumed", "campaign", "A campaign was resumed."),
    WebhookEventType("campaign.completed", "campaign", "A campaign finished."),
    WebhookEventType("campaign.cancelled", "campaign", "A campaign was cancelled."),
    WebhookEventType(
        "callback.requested", "callback", "A customer callback was requested."
    ),
    WebhookEventType(
        "callback.completed", "callback", "A customer callback was completed."
    ),
    WebhookEventType("callback.failed", "callback", "A customer callback failed."),
    WebhookEventType(
        "callback.cancelled", "callback", "A customer callback was cancelled."
    ),
    WebhookEventType(
        "high_risk_action.submitted",
        "high_risk_action",
        "A high-risk action was submitted for policy review.",
    ),
    WebhookEventType(
        "high_risk_action.pending_approval",
        "high_risk_action",
        "A high-risk action is waiting for human approval.",
    ),
    WebhookEventType(
        "high_risk_action.succeeded",
        "high_risk_action",
        "A high-risk action completed successfully on the enterprise ledger.",
    ),
    WebhookEventType(
        "high_risk_action.failed",
        "high_risk_action",
        "A high-risk action failed on the enterprise ledger.",
    ),
    WebhookEventType(
        "high_risk_action.unknown",
        "high_risk_action",
        "A high-risk action ended in an unknown ledger state and needs reconcile.",
    ),
    WebhookEventType(
        "high_risk_action.rejected",
        "high_risk_action",
        "A high-risk action was rejected by an approver.",
    ),
)

PUBLIC_EVENT_NAMES: frozenset[str] = frozenset(e.name for e in PUBLIC_EVENT_TYPES)

# Internal outbox event type -> public event type. Identity mappings are explicit
# so a new internal event is never published by accident.
_INTERNAL_TO_PUBLIC: dict[str, str] = {
    **{name: name for name in PUBLIC_EVENT_NAMES},
    "interaction.handoff_requested": "interaction.escalated",
}


def public_event_type(internal_event_type: str) -> str | None:
    """Return the public event name for an internal type, or ``None``."""

    return _INTERNAL_TO_PUBLIC.get(internal_event_type)


def catalog_as_dicts() -> list[dict[str, str]]:
    return [
        {"name": e.name, "group": e.group, "description": e.description}
        for e in PUBLIC_EVENT_TYPES
    ]


def public_payload(envelope: dict[str, Any], public_type: str) -> dict[str, Any]:
    """Build the customer-facing message body from an outbox envelope."""

    data = envelope.get("payload")
    return {
        "id": envelope["event_id"],
        "type": public_type,
        "organisation_id": envelope.get("organisation_id"),
        "occurred_at": envelope.get("occurred_at"),
        "data": {
            "resource_type": envelope.get("aggregate_type"),
            "resource_id": envelope.get("aggregate_id"),
            **(data if isinstance(data, dict) else {}),
        },
    }


EXAMPLE_ORGANISATION_ID = "00000000-0000-4000-8000-000000000001"
EXAMPLE_RESOURCE_ID = "00000000-0000-4000-8000-000000000002"


def example_payload(event: WebhookEventType) -> dict[str, Any]:
    """A sample body for ``event`` in the same public shape real messages use.

    Shown in the event schema and sent by "Send test event".
    """

    return {
        "id": "00000000-0000-4000-8000-000000000000",
        "type": event.name,
        "organisation_id": EXAMPLE_ORGANISATION_ID,
        "occurred_at": "2026-01-01T09:00:00+00:00",
        "data": {"resource_type": event.group, "resource_id": EXAMPLE_RESOURCE_ID},
    }

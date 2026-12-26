"""What each webhook event carries, for the ``webhooks`` section of the spec."""

from typing import Any

from apps.developer.catalog import PUBLIC_EVENT_TYPES, WebhookEventType
from apps.developer.public_api import examples

ACTION_ID = "f0e1d2c3-b4a5-4968-8776-655443322110"

_ACTION = {"request_id": ACTION_ID, "code": "refund", "amount": "25000.00"}
_FINISHED_ACTION = {**_ACTION, "currency": "NGN"}

# The fields of ``data`` beyond ``resource_type`` and ``resource_id``.
_DATA: dict[str, dict[str, Any]] = {
    "interaction.completed": {"channel": "voice"},
    "interaction.escalated": {
        "queue_id": examples.QUEUE_ID,
        "reason": "Customer asked for a person",
        "has_available_agents": True,
    },
    "interaction.ai_enrichment_completed": {
        "interaction_id": examples.INTERACTION_ID,
        "summary_version": 1,
        "status": "completed",
    },
    "campaign.created": {"name": "December repayment reminders"},
    "campaign.approved": {"approved_by": "a1b2c3d4-e5f6-4a7b-8c9d-0e1f2a3b4c5d"},
    "campaign.scheduled": {
        "scheduled_start": "2026-12-01T09:00:00+00:00",
        "scheduled_end": "2026-12-05T17:00:00+00:00",
    },
    "campaign.started": {"run_started_at": "2026-12-01T09:14:05+00:00"},
    "campaign.paused": {"reason": "Phone line down"},
    "campaign.completed": {"run_finished_at": "2026-12-01T16:40:00+00:00"},
    "callback.requested": {
        "phone_number": "+2348012345678",
        "preferred_at": "2026-12-02T10:00:00+00:00",
    },
    "callback.completed": {"phone_number": "+2348012345678"},
    "callback.failed": {"reason": "attempts_exhausted"},
    "callback.cancelled": {"reason": "Customer called back"},
    "high_risk_action.submitted": _ACTION,
    "high_risk_action.pending_approval": {
        "request_id": ACTION_ID,
        "amount": "25000.00",
        "roles": ["finance"],
    },
    "high_risk_action.succeeded": {**_FINISHED_ACTION, "status": "succeeded"},
    "high_risk_action.failed": {**_FINISHED_ACTION, "status": "failed"},
    "high_risk_action.unknown": {**_FINISHED_ACTION, "status": "unknown"},
    "high_risk_action.rejected": {**_FINISHED_ACTION, "status": "rejected"},
}

_RESOURCES = {
    "interaction": ("interaction", examples.INTERACTION_ID),
    "campaign": ("campaign", examples.CAMPAIGN_ID),
    "callback": ("callback_request", examples.CALLBACK_ID),
    "high_risk_action": ("action_request", ACTION_ID),
}

HEADERS = [
    {
        "in": "header",
        "name": name,
        "required": True,
        "schema": {"type": "string"},
        "example": example,
        "description": description,
    }
    for name, example, description in (
        (
            "webhook-id",
            "msg_2b7Qd1XkWm",
            "The message's ID. It stays the same on every retry, so use it to "
            "ignore repeats.",
        ),
        (
            "webhook-timestamp",
            "1796116447",
            "When this attempt was sent, in seconds since 1970.",
        ),
        (
            "webhook-signature",
            "v1,g0hM9SsE+OTPJTGt/tmIKtSyZlE3uFJELVlNIOLJ1OE=",
            "One or more signatures, separated by spaces. See Verify signatures.",
        ),
    )
]


def _example(event: WebhookEventType) -> dict[str, Any]:
    resource_type, resource_id = _RESOURCES[event.group]
    return {
        "id": "4c3b2a19-0807-4f6e-9d5c-4b3a29180706",
        "type": event.name,
        "organisation_id": examples.WORKSPACE_ID,
        "occurred_at": "2026-12-01T09:18:47+00:00",
        "data": {
            "resource_type": resource_type,
            "resource_id": resource_id,
            **_DATA.get(event.name, {}),
        },
    }


def _schema(event: WebhookEventType) -> dict[str, Any]:
    text = {"type": "string"}
    resource_type = _RESOURCES[event.group][0]
    return {
        "type": "object",
        "required": ["id", "type", "organisation_id", "occurred_at", "data"],
        "properties": {
            "id": {**text, "format": "uuid", "description": "The event's ID."},
            "type": {**text, "enum": [event.name], "description": "The event type."},
            "organisation_id": {
                **text,
                "format": "uuid",
                "description": "Your workspace ID.",
            },
            "occurred_at": {
                **text,
                "format": "date-time",
                "description": "When it happened.",
            },
            "data": {
                "type": "object",
                "description": "What it happened to. More fields may be added.",
                "required": ["resource_type", "resource_id"],
                "properties": {
                    "resource_type": {
                        **text,
                        "enum": [resource_type],
                        "description": "What kind of record it is.",
                    },
                    "resource_id": {
                        **text,
                        "format": "uuid",
                        "description": "The record's ID.",
                    },
                },
                "additionalProperties": True,
            },
        },
    }


def build_webhooks() -> dict[str, Any]:
    return {
        event.name: {
            "post": {
                "operationId": "webhook_" + event.name.replace(".", "_"),
                "summary": event.name,
                "description": event.description,
                "parameters": HEADERS,
                "requestBody": {
                    "required": True,
                    "content": {
                        "application/json": {
                            "schema": _schema(event),
                            "example": _example(event),
                        }
                    },
                },
                "responses": {
                    "200": {
                        "description": "Reply with any 2xx status within 30 seconds. "
                        "Anything else is tried again."
                    }
                },
            }
        }
        for event in PUBLIC_EVENT_TYPES
    }

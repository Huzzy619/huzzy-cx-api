"""One sample request and response per endpoint, telling a single story:
a customer of a bank calls about a card, and a repayment campaign runs."""

from typing import Any

WORKSPACE_ID = "3f0c1a52-7d7e-4c0b-9a51-2f6f0d6b8e10"
INTERACTION_ID = "8a6f2f0e-52c1-4e0c-8f8e-6c1f7e0b9d21"
CUSTOMER_ID = "c2b5a7d4-1f3e-4a6b-8c9d-0e1f2a3b4c5d"
CAMPAIGN_ID = "5d9e8c7b-6a5f-4e3d-9c2b-1a0f9e8d7c6b"
CONTACT_ID = "e7d6c5b4-a392-4817-9f6e-5d4c3b2a1908"
CALLBACK_ID = "b1c2d3e4-f5a6-4b7c-8d9e-0f1a2b3c4d5e"
CHANNEL_ID = "16b8a480-a7b7-446e-9a21-a24ed76619a6"
CENTRE_ID = "63e397d4-dfbd-4329-8457-8609592aa8e1"
VOICE_AGENT_ID = "26f8f912-f957-4b55-ad36-cc836c72b593"
VOICE_VERSION_ID = "50e046f7-2fcc-448f-ac3c-d1b887ce596d"
QUEUE_ID = "49f0c385-9833-4477-8577-91596e2db14f"
RECORDING_ID = "03290e00-f171-4ee1-9652-ab143249fb23"
AUDIENCE_ID = "7c1d2e3f-4a5b-4c6d-8e7f-901a2b3c4d5e"
ATTEMPT_ID = "9b8a7c6d-5e4f-4a3b-8c2d-1e0f9a8b7c6d"
ENDPOINT_ID = "ep_2nZrXq7Yk1WcT5sVb8Lm3PdGh4J"
MESSAGE_ID = "msg_2nZs0bQ4Rf6KxU9tNc7Ha1WeYv3"
CASE_ID = "178a4e40-2fc6-4c76-99c8-6c2fca197530"

STARTED = "2026-12-01T09:14:05Z"
ENDED = "2026-12-01T09:18:47Z"


def _page(*items: dict[str, Any]) -> dict[str, Any]:
    return {"items": list(items), "count": len(items), "page": 1, "page_size": 20}


INTERACTION = {
    "id": INTERACTION_ID,
    "channel": "voice",
    "direction": "inbound",
    "status": "completed",
    "queue": {"id": QUEUE_ID, "name": "Card support"},
    "customer": {"id": CUSTOMER_ID, "display_name": "Tola Adebayo"},
    "started_at": STARTED,
    "answered_at": "2026-12-01T09:14:07Z",
    "ended_at": ENDED,
    "disposition_code": "resolved",
    "ai_enrichment_status": "completed",
    "is_simulation": False,
    "is_sample": False,
    "placed_by": "",
    "contact_name": "",
    "capabilities": {"hold": False, "transfer": False, "recording_available": True},
}

CAMPAIGN = {
    "id": CAMPAIGN_ID,
    "contact_centre_id": CENTRE_ID,
    "channel_connection_id": CHANNEL_ID,
    "voice_agent_id": VOICE_AGENT_ID,
    "voice_agent_version_id": VOICE_VERSION_ID,
    "workflow_definition_id": None,
    "name": "December repayment reminders",
    "description": "Remind customers before their due date.",
    "purpose": "collections",
    "status": "approved",
    "scheduled_start": None,
    "scheduled_end": None,
    "contact_hours_start": "09:00:00",
    "contact_hours_end": "17:00:00",
    "max_calls_per_minute": 60,
    "max_concurrent_calls": 25,
    "attempt_cap": 3,
    "retry_after_seconds": 300,
    "estimated_minutes_per_attempt": 3,
    "approved_at": "2026-12-01T08:00:00Z",
    "run_started_at": None,
    "run_finished_at": None,
    "pause_reason": "",
    "created_at": "2026-11-30T15:20:00Z",
}
RUNNING = {**CAMPAIGN, "status": "running", "run_started_at": STARTED}

CONTACT = {
    "id": CONTACT_ID,
    "campaign_id": CAMPAIGN_ID,
    "audience_id": AUDIENCE_ID,
    "phone_number": "+2348012345678",
    "priority": 100,
    "consent_ref": "LOAN-APP-1187",
    "consent_at": "2026-10-04T11:00:00Z",
    "consent_purpose": "collections",
    "time_zone": "Africa/Lagos",
    "status": "finished",
    "attempt_count": 1,
    "last_attempt_at": STARTED,
    "next_available_at": None,
    "finished_reason": "answered",
    "attributes": {"name": "Tola Adebayo", "due_date": "2026-12-15"},
}

CALLBACK = {
    "id": CALLBACK_ID,
    "interaction_id": None,
    "contact_centre_id": CENTRE_ID,
    "channel_connection_id": CHANNEL_ID,
    "queue_id": None,
    "voice_agent_id": VOICE_AGENT_ID,
    "phone_number": "+2348012345678",
    "callback_reason": "Question about a card fee",
    "status": "scheduled",
    "preferred_at": "2026-12-02T10:00:00Z",
    "expires_at": "2026-12-02T16:00:00Z",
    "attempt_count": 0,
    "last_attempt_at": None,
    "completed_at": None,
    "cancelled_at": None,
    "cancel_reason": "",
    "fail_reason": "",
    "created_at": "2026-12-01T12:00:00Z",
}

VOICE_AGENT = {
    "id": VOICE_AGENT_ID,
    "name": "Card support",
    "status": "active",
    "live_version": 3,
}

WEBHOOK_ENDPOINT = {
    "id": ENDPOINT_ID,
    "url": "https://example.com/kora/events",
    "description": "CRM",
    "event_types": ["interaction.completed"],
    "disabled": False,
    "created_at": "2026-12-01T08:00:00Z",
}

SUPPORT_CASE = {
    "id": CASE_ID,
    "reference": "CASE-2207",
    "subject": "Card fee charged twice",
    "status": "open",
    "customer_id": CUSTOMER_ID,
    "external_reference": "",
    "created_via": "voice",
    "created_at": ENDED,
    "updated_at": ENDED,
}

CUSTOMER = {
    "id": CUSTOMER_ID,
    "display_name": "Tola Adebayo",
    "external_reference": "CRM-1187",
    "email": "to••@example.com",
    "conversation_count": 3,
    "last_contact_at": "2026-12-01T09:30:00Z",
}

EXPORT_ROW = {
    "id": INTERACTION_ID,
    "channel": "voice",
    "status": "completed",
    "is_simulation": False,
    "disposition_code": "resolved",
    "duration_seconds": 282,
    "started_at": "2026-12-01T09:14:05+00:00",
    "ended_at": "2026-12-01T09:18:47+00:00",
    "voice_agent_version_id": VOICE_VERSION_ID,
}
EXPORT_CSV = (
    ",".join(EXPORT_ROW)
    + "\n"
    + ",".join(str(value) for value in EXPORT_ROW.values())
    + "\n"
)

RESPONSES: dict[str, Any] = {
    "listInteractions": _page(INTERACTION),
    "exportInteractions": {"format": "json", "count": 1, "rows": [EXPORT_ROW]},
    "getInteraction": INTERACTION,
    "getInteractionTimeline": {
        "items": [
            {
                "kind": "started",
                "at": STARTED,
                "at_ms": 0,
                "text": "Conversation started",
                "provenance": "system",
                "payload": {},
                "order": None,
            },
            {
                "kind": "tool",
                "at": "2026-12-01T09:15:20Z",
                "at_ms": 75000,
                "text": "search_approved_knowledge",
                "provenance": "verified",
                "payload": {"status": "succeeded", "result": {}},
                "order": None,
            },
        ]
    },
    "getInteractionSummary": {
        "interaction_id": INTERACTION_ID,
        "version": 1,
        "status": "completed",
        "review_status": "draft",
        "summary": "The customer asked why a replacement card fee was charged. "
        "The agent explained the fee and the customer was satisfied.",
        "executive_summary": "Card fee explained; no follow-up needed.",
        "primary_intent": "card_fee_question",
        "issue_category": "cards",
        "disposition_draft": "resolved",
        "structured_outcome": {
            "sentiment": "positive",
            "needs_followup": False,
            "followup_kind": "none",
            "followup_note": "",
        },
        "model_name": "",
        "ai_enrichment_status": "completed",
        "session_usage": {},
    },
    "listInteractionTools": _page(
        {
            "id": "2f133388-87a8-4754-acfa-e970d24a9a4b",
            "tool_name": "search_approved_knowledge",
            "status": "succeeded",
            "raw_status": "succeeded",
            "error_code": "",
            "result": {"query": "replacement debit card fee"},
            "created_at": "2026-12-01T09:15:20Z",
        }
    ),
    "listInteractionTranscripts": _page(
        {
            "id": "b456d0c8-c68f-4180-8e80-5cc654d74081",
            "format": "json",
            "status": "available",
            "word_count": 14,
            "retention_due_at": "2027-03-01T09:18:47Z",
            "text": "assistant: Hello, how can I help?\n"
            "user: Why was I charged a card fee?",
            "turns": [
                {
                    "role": "assistant",
                    "text": "Hello, how can I help?",
                    "at_seconds": 1.7,
                    "interrupted": False,
                },
                {
                    "role": "user",
                    "text": "Why was I charged a card fee?",
                    "at_seconds": 4.2,
                    "interrupted": False,
                },
            ],
        }
    ),
    "listInteractionRecordings": _page(
        {
            "id": RECORDING_ID,
            "status": "available",
            "storage_kind": "object_storage",
            "duration_seconds": 282,
            "started_at": STARTED,
            "retention_due_at": "2027-03-01T09:14:05Z",
        }
    ),
    "getRecordingPlayback": {
        "recording_id": RECORDING_ID,
        "url": "https://storage.example.com/recording.ogg?signature=...",
        "expires_in": 900,
        "content_type": "audio/ogg",
    },
    "listCustomers": _page(CUSTOMER),
    "getCustomer": {
        **CUSTOMER,
        "identifiers": [
            {
                "id": "d4c3b2a1-0f9e-4d8c-b7a6-958473625140",
                "identifier_type": "phone",
                "masked": "+234•••••5678",
                "verified": True,
            }
        ],
        "created_at": STARTED,
    },
    "listSupportCases": _page(SUPPORT_CASE),
    "getSupportCase": SUPPORT_CASE,
    "listCampaigns": _page(CAMPAIGN),
    "getCampaign": CAMPAIGN,
    "previewCampaign": {
        "campaign_id": CAMPAIGN_ID,
        "status": "approved",
        "can_approve": True,
        "total_contacts": 500,
        "eligible_contacts": 488,
        "blocked_contacts": 12,
        "invalid_contacts": 0,
        "checks": [
            {
                "code": "suppression",
                "label": "Opt-outs and suppression",
                "passed": False,
                "blocking": False,
                "message": "12 contact(s) will be blocked by opt-out or "
                "suppression rules.",
                "affected_contacts": 12,
            }
        ],
        "expected_charge_credits": 14640,
        "retry_ceiling_credits": 43920,
        "rate_credits_per_connected_minute": 10,
        "estimated_minutes_per_attempt": 3,
        "pricing_status": "provisional",
        "pricing_note": "Forecast only.",
    },
    "estimateCampaign": {
        "campaign_id": CAMPAIGN_ID,
        "eligible_contacts": 488,
        "total_contacts": 500,
        "minutes_per_attempt": 3,
        "attempt_cap": 3,
        "credits_per_connected_minute": 10,
        "naira_per_credit": "1",
        "expected_credits": 14640,
        "ceiling_credits": 43920,
        "expected_ngn": "14640.00",
        "ceiling_ngn": "43920.00",
        "contact_hours_start": "09:00",
        "contact_hours_end": "17:00",
        "max_calls_per_minute": 60,
        "max_concurrent_calls": 25,
        "windows": [
            {
                "time_zone": "Africa/Lagos",
                "contacts": 488,
                "local_time": "10:14",
                "in_window": True,
            }
        ],
        "pricing_status": "provisional",
        "pricing_note": "Estimate only.",
    },
    "startCampaign": RUNNING,
    "pauseCampaign": {**RUNNING, "status": "paused", "pause_reason": "Phone line down"},
    "resumeCampaign": RUNNING,
    "completeCampaign": {
        **RUNNING,
        "status": "completed",
        "run_finished_at": "2026-12-01T16:40:00Z",
    },
    "getCampaignFunnel": {
        "campaign_id": CAMPAIGN_ID,
        "status": "running",
        "contacts": 500,
        "dialled": 320,
        "reached": 214,
        "completed": 201,
        "resolved": 176,
        "attempts": 395,
        "by_disposition": [{"code": "resolved", "count": 176}],
        "by_status": [
            {"status": "completed", "count": 201},
            {"status": "abandoned", "count": 194},
        ],
        "updated_at": "2026-12-01T12:30:00Z",
    },
    "listCampaignMetrics": _page(
        {
            "id": "604fbb43-0220-49fd-a1e5-bccbee33d4f6",
            "campaign_id": CAMPAIGN_ID,
            "period_start": "2026-12-01",
            "period_end": "2026-12-01",
            "dialed_count": 395,
            "connected_count": 201,
            "abandoned_count": 194,
            "failed_count": 0,
            "completed_count": 201,
            "unknown_count": 0,
            "opted_out_count": 2,
        }
    ),
    "listCampaignAttempts": _page(
        {
            "id": ATTEMPT_ID,
            "campaign_id": CAMPAIGN_ID,
            "campaign_contact_id": CONTACT_ID,
            "callback_request_id": None,
            "interaction_id": INTERACTION_ID,
            "provider_call_id": "call_8f1b2c",
            "status": "completed",
            "attempt_number": 1,
            "error_code": "",
            "error_message": "",
            "connected_at": "2026-12-01T09:14:07Z",
            "ended_at": ENDED,
            "reconciled_at": ENDED,
            "created_at": STARTED,
        }
    ),
    "listCampaignAudiences": _page(
        {
            "id": AUDIENCE_ID,
            "campaign_id": CAMPAIGN_ID,
            "name": "Due in December",
            "status": "ready",
            "source_reference": "december.csv",
            "consent_attested": True,
            "consent_attested_by_id": "a1b2c3d4-e5f6-4a7b-8c9d-0e1f2a3b4c5d",
            "consent_attested_at": "2026-11-30T15:30:00Z",
            "total_contacts": 500,
            "invalid_contacts": 0,
        }
    ),
    "listCampaignContacts": _page(CONTACT),
    "getCampaignContact": {
        "id": CONTACT_ID,
        "phone_number": "+2348012345678",
        "name": "Tola Adebayo",
        "attributes": CONTACT["attributes"],
        "consent_ref": "LOAN-APP-1187",
        "consent_at": "2026-10-04T11:00:00Z",
        "time_zone": "Africa/Lagos",
        "status": "finished",
        "attempt_count": 1,
        "finished_reason": "answered",
        "next_available_at": None,
        "attempts": [
            {
                "id": ATTEMPT_ID,
                "attempt_number": 1,
                "status": "completed",
                "error_code": "",
                "error_message": "",
                "interaction_id": INTERACTION_ID,
                "disposition": "resolved",
                "connected_at": "2026-12-01T09:14:07Z",
                "ended_at": ENDED,
                "created_at": STARTED,
            }
        ],
    },
    "listCallbacks": _page(CALLBACK),
    "createCallback": CALLBACK,
    "cancelCallback": {
        **CALLBACK,
        "status": "cancelled",
        "cancelled_at": "2026-12-01T13:00:00Z",
        "cancel_reason": "Customer called back",
    },
    "listVoiceAgents": _page(VOICE_AGENT),
    "getVoiceAgent": VOICE_AGENT,
    "listVoiceChannels": _page(
        {"id": CHANNEL_ID, "phone_number": "+2342013300000", "status": "active"}
    ),
    "listWebhookEndpoints": [WEBHOOK_ENDPOINT],
    "createWebhookEndpoint": WEBHOOK_ENDPOINT,
    "updateWebhookEndpoint": {**WEBHOOK_ENDPOINT, "disabled": True},
    "getWebhookSecret": {"secret": "whsec_your_signing_secret"},
    "rotateWebhookSecret": {"secret": "whsec_your_new_signing_secret"},
    "sendWebhookTest": {"message_id": MESSAGE_ID},
    "listWebhookDeliveries": [
        {
            "id": "atmpt_2nZs1dT8Vg5LyW0uPe9Jb2XfZw4",
            "message_id": MESSAGE_ID,
            "event_type": "interaction.completed",
            "status": "succeeded",
            "response_status_code": 200,
            "response_duration_ms": 184,
            "attempted_at": ENDED,
        }
    ],
    "listPlans": [
        {
            "code": "kora_starter_monthly",
            "tier": "starter",
            "name": "Starter",
            "interval": "monthly",
            "interval_months": 1,
            "currency": "NGN",
            "workspace_amount_cents": 4500000,
            "workspace_monthly_amount_cents": 4500000,
            "seat_amount_cents": 3800000,
            "seat_billed_monthly": True,
            "max_seats": 10,
            "rank": 1,
            "features": ["Up to 10 active seats", "Developer API and webhooks"],
            "entitlements": {"developer_api": True, "webhooks": True},
        }
    ],
    "getRateCard": {
        "currency": "NGN",
        "credit_price": 1.0,
        "rates": [
            {
                "key": "voice_minute",
                "label": "AI voice, per connected minute",
                "unit": "minute",
                "credits": 10,
                "note": "Provisional rate, held per connected minute on calls.",
            }
        ],
    },
}

REQUESTS: dict[str, Any] = {
    "pauseCampaign": {"reason": "Phone line down"},
    "createCallback": {
        "phone_number": "+2348012345678",
        "channel_connection_id": CHANNEL_ID,
        "voice_agent_id": VOICE_AGENT_ID,
        "callback_reason": "Question about a card fee",
        "preferred_at": "2026-12-02T10:00:00Z",
        "expires_at": "2026-12-02T16:00:00Z",
        "variables": {"first_name": "Ada", "card_ending": "4021"},
    },
    "cancelCallback": {"reason": "Customer called back"},
    "createWebhookEndpoint": {
        "url": "https://example.com/kora/events",
        "description": "CRM",
        "event_types": ["interaction.completed"],
    },
    "updateWebhookEndpoint": {"disabled": True},
    "sendWebhookTest": {"event_type": "interaction.completed"},
}

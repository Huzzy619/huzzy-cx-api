"""Read operations Ask Kora does not cover, and why (AK18, ASK-TOOL-22).

Every read operation in the API is covered by a tool, listed here as
``EXCLUDED`` with a reason that will not change, or listed as ``NOT_YET``
because it is a known gap with a tool still to write. A new route that is in
none of these fails ``test_ak18_coverage.py``, so the list cannot fall behind.

Paths are written without the ``/api/v1/{organisation_id}`` prefix.
"""

SECRETS = "Holds keys, secrets or sign-in factors, which Ask Kora never reads."
FILE = "A file download or export, not something to read out."
OWN_PAGE = "Ask Kora's own data, managed on its own pages and settings."
PLUMBING = "Feeds an app screen or setting, not a question a person asks."
LIVE_CALL = "Only meaningful during a live call, on the screen that call opens."

EXCLUDED: dict[str, str] = {
    "/api/v1/auth/me/mfa": SECRETS,
    "/developers/api-keys": SECRETS,
    "/developers/api-scopes": SECRETS,
    "/developers/webhook-endpoints": SECRETS,
    "/developers/webhook-endpoints/{endpoint_id}/secret": SECRETS,
    "/audit/security/export": FILE,
    "/interactions/export": FILE,
    "/campaigns/audience-template": FILE,
    "/campaigns/audience-template.csv": FILE,
    "/campaigns/{campaign_id}/audience/imports/{import_id}/errors.csv": FILE,
    "/voice-agents/{agent_id}/scenarios/export": FILE,
    "/assistant/voice/voices/{slug}/sample": FILE,
    "/assistant/voice/intro/{name}": FILE,
    "/assistant/voice/settings": OWN_PAGE,
    "/assistant/voice/voices": OWN_PAGE,
    "/interactions/{interaction_id}/attachments/{asset_id}": FILE,
    "/interactions/{interaction_id}/recordings/{recording_id}/playback": FILE,
    "/assistant/insights/config": OWN_PAGE,
    "/assistant/insights/daily": OWN_PAGE,
    "/assistant/memories": OWN_PAGE,
    "/connected-apps": PLUMBING,
    "/assistant/plans": OWN_PAGE,
    "/assistant/plans/{plan_id}": OWN_PAGE,
    "/assistant/saved-answers": OWN_PAGE,
    "/assistant/saved-answers/{saved_id}": OWN_PAGE,
    "/assistant/settings": OWN_PAGE,
    "/assistant/suggestions": OWN_PAGE,
    "/assistant/threads": OWN_PAGE,
    "/assistant/threads/{thread_id}/messages": OWN_PAGE,
    "/assistant/usage": OWN_PAGE,
    "/api/v1/mobile/config": PLUMBING,
    "/mobile/home": PLUMBING,
    "/mobile/reports": PLUMBING,
    "/mobile/widgets/summary": PLUMBING,
    "/onboarding/profile": PLUMBING,
    "/me/preferences": PLUMBING,
    "/notifications/preferences": PLUMBING,
    "/workspace/calls/active": LIVE_CALL,
    "/workspace/offers": LIVE_CALL,
    "/direct-calls/active": LIVE_CALL,
    "/direct-calls/options": LIVE_CALL,
    "/direct-calls/{call_id}": LIVE_CALL,
    "/integrations/tool-labels": PLUMBING,
    "/crm/conversations": "Whole phone numbers, for putting right what a CRM missed.",
    "/customers/import": "The columns and template of the import form.",
    "/help-desk/options": PLUMBING,
    "/help-desk/tools": PLUMBING,
    "/tickets/draft": PLUMBING,
    "/workflows/agent-versions": PLUMBING,
    "/workspace/interactions/{interaction_id}/screen-pop": LIVE_CALL,
}

# Known gaps. Each is a tool still to write, grouped by the slice it belongs to.
NOT_YET: dict[str, str] = {
    "/crm": "Whether a CRM is connected and working.",
    "/customers/identity-check": "How customers' identity is checked.",
    **{
        path: "Tickets: where each one got to, its types and the help desk."
        for path in ("/help-desk", "/ticket-types", "/tickets")
    },
    **{
        path: "Pricing and plans catalogue."
        for path in ("/api/v1/plans", "/api/v1/rate-card")
    },
    **{
        path: "Billing detail: the balance, payments and status."
        for path in (
            "/billing/credits",
            "/billing/payments/{reference}",
            "/billing/status",
        )
    },
    **{
        path: "Campaign detail: contacts, attempts, audiences, estimate."
        for path in (
            "/campaigns/board",
            "/campaigns/callbacks",
            "/campaigns/suppressions",
            "/campaigns/{campaign_id}",
            "/campaigns/{campaign_id}/attempts",
            "/campaigns/{campaign_id}/audience/imports/{import_id}",
            "/campaigns/{campaign_id}/audiences",
            "/campaigns/{campaign_id}/contacts",
            "/campaigns/{campaign_id}/contacts/{contact_id}",
            "/campaigns/{campaign_id}/estimate",
            "/campaigns/{campaign_id}/preview",
        )
    },
    **{
        path: "Contact centre setup and telephony."
        for path in (
            "/contact-centres/{centre_id}",
            "/contact-centres/{centre_id}/channels",
            "/voice-channels",
            "/messaging/channels/{channel_id}/templates",
            "/telephony/config",
            "/telephony/trunks",
            "/telephony/whatsapp/connections",
            "/telephony/whatsapp/status",
        )
    },
    **{
        path: "Developer webhooks (health and deliveries)."
        for path in (
            "/developers/webhook-endpoints/{endpoint_id}/deliveries",
            "/developers/webhook-events",
            "/developers/webhook-health",
        )
    },
    **{
        path: "Knowledge sources and integrations."
        for path in (
            "/integrations/knowledge/formats",
            "/integrations/knowledge/sources",
            "/integrations/knowledge/sources/{source_id}",
            "/integrations/knowledge/sources/{source_id}/documents",
            "/integrations/knowledge/status",
            "/integrations/sources",
            "/integrations/sources/{source_id}",
            "/integrations/sources/{source_id}/tools",
            "/action-definitions",
            "/action-definitions/{definition_id}",
        )
    },
    **{
        path: "A conversation's timeline, messages, recordings and review."
        for path in (
            "/interactions/quality/{evaluation_id}",
            "/interactions/{interaction_id}/conversation",
            "/interactions/{interaction_id}/interventions",
            "/interactions/{interaction_id}/recordings",
            "/interactions/{interaction_id}/timeline",
            "/messaging/interactions/{interaction_id}/messages",
        )
    },
    **{
        path: "People and workspace: team, presence, dispositions, requests."
        for path in (
            "/agents/presence",
            "/organisations/me",
            "/organisations/me/users",
            "/workspace/dispositions",
            "/actions/{request_id}",
        )
    },
    **{
        path: "Voice agent detail and test suite."
        for path in (
            "/suite/agents",
            "/suite/runs/{run_id}",
            "/suite/settings",
            "/voice-agents/provider-catalog",
            "/voice-agents/{agent_id}",
            "/voice-agents/{agent_id}/publish-gate",
            "/voice-agents/{agent_id}/scenarios",
            "/voice-agents/{agent_id}/suite/scenarios",
            "/voice-agents/{agent_id}/suite/templates",
            "/voice-agents/{agent_id}/suite/usage",
            "/voice-agents/{agent_id}/template",
            "/voice-agents/{agent_id}/versions/latest",
            "/voice-agents/{agent_id}/versions/{a}/diff/{b}",
        )
    },
    **{
        path: "Workflow runs and versions."
        for path in (
            "/workflows/definitions/{definition_id}/runs",
            "/workflows/definitions/{definition_id}/runs/{run_id}/path",
            "/workflows/definitions/{definition_id}/versions",
            "/workflows/definitions/{definition_id}/versions/{version}",
            "/workflows/runs/{run_id}",
        )
    },
}

"""Every page of the console, for "take me to…" (AK17, ASK-VOICE-53).

``pages.py`` says what Kora knows about the page you are on. This says where
Kora can take you. Each entry has the words people use for the page, its web
route, and its mobile route (None when the phone app has no such screen, so
Kora can say it is on the web console).

Access is not repeated here. The web console's own route guard
(``personaAllows`` in ``lib/persona.ts``) and the phone app's tab rules decide
who may open a page, and each client offers Kora only the pages that guard
lets the signed-in user open. A check in both client repos fails when a route
is neither listed here nor excluded with a reason (ASK-VOICE-54).
"""

from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class NavPage:
    key: str
    title: str
    # One line, in the words a person would use, so "my approvals" and
    # "webhooks" find their page.
    about: str
    # None when the web console has no such page (a phone-only screen).
    web_route: str | None
    mobile_route: str | None = None


@dataclass(frozen=True)
class Excluded:
    route: str
    reason: str


NAVIGATION: tuple[NavPage, ...] = (
    NavPage(
        "home",
        "Overview",
        "The home page: how today is going. Overview, dashboard, start page.",
        "/app",
        "/(app)/(tabs)/home",
    ),
    NavPage(
        "ask",
        "Ask Kora",
        "The full Ask Kora page with all your conversations and plans.",
        "/app/ask",
        "/(app)/(tabs)/ask",
    ),
    NavPage(
        "ask_memory",
        "What Kora remembers",
        "What Ask Kora remembers about you, to review or delete. Memory.",
        "/app/ask/memory",
        "/(app)/settings/ask-kora",
    ),
    NavPage(
        "ask_voice",
        "Ask Kora voice",
        "Your voice for Ask Kora, live captions, and the voice welcome. On the web "
        "these are on My profile.",
        "/app/profile",
        "/(app)/settings/ask-kora-voice",
    ),
    NavPage(
        "conversations",
        "Conversations",
        "Every call and message: search, filter, replay. Interactions, calls, chats.",
        "/app/interactions",
        "/(app)/(tabs)/conversations",
    ),
    NavPage(
        "customers",
        "Customers",
        "People who contact you and their history. Contacts, customer records, import "
        "from a file or CSV.",
        "/app/customers",
        "/(app)/(tabs)/customers",
    ),
    NavPage(
        "tickets",
        "Tickets",
        "Complaints and requests raised for the team, and whether each one reached "
        "the help desk.",
        "/app/tickets",
    ),
    NavPage(
        "reports",
        "Reports",
        "Charts and figures: volume, escalations, wait times, cost. Analytics.",
        "/app/reports",
        "/(app)/reports",
    ),
    NavPage(
        "daily_insights",
        "Daily insights",
        "The morning summary of what changed. Insights digest.",
        "/app/settings/insights",
        "/(app)/reports/insights",
    ),
    NavPage(
        "notifications",
        "Notifications",
        "Alerts and things waiting for you. Inbox, alerts.",
        "/app/notifications",
        "/(app)/(tabs)/alerts",
    ),
    NavPage(
        "profile",
        "My profile",
        "Your own details and sign-in. Account, me.",
        "/app/profile",
        "/(app)/(tabs)/me",
    ),
    NavPage(
        "floor",
        "Floor",
        "Live view of queues, agents and calls right now. Supervisor, wallboard.",
        "/app/supervisor",
        "/(app)/(tabs)/floor",
    ),
    NavPage(
        "floor_agents",
        "Agents on the floor",
        "Your human agents and how they are doing. Staff, team members.",
        "/app/supervisor/agents",
    ),
    NavPage(
        "floor_queues",
        "Queues",
        "Queues and their waiting customers. Waiting lines.",
        "/app/supervisor/queues",
    ),
    NavPage(
        "approvals",
        "Approvals",
        "Requests waiting for someone to approve or reject. My approvals.",
        "/app/supervisor/approvals",
        "/(app)/(tabs)/approvals",
    ),
    NavPage(
        "quality_reviews",
        "Quality reviews",
        "Grading and reviewing conversations. QA, QA studio, scorecards.",
        "/app/supervisor/qa-studio",
        "/(app)/quality",
    ),
    NavPage(
        "escalation_desk",
        "Escalation desk",
        "Where handed-over conversations arrive for a human. Desk, inbox, omnichannel.",
        "/app/workspace/omnichannel",
        "/(app)/(tabs)/desk",
    ),
    NavPage(
        "my_history",
        "My history",
        "Conversations you handled.",
        "/app/workspace/history",
    ),
    NavPage(
        "my_performance",
        "My performance",
        "How you are doing: your own figures.",
        "/app/workspace/performance",
    ),
    NavPage(
        "voice_agents",
        "Voice agents",
        "Your AI agents: build, edit, test and publish them. AI agents, bots.",
        "/app/designer/voice-agents",
        "/(app)/agents",
    ),
    NavPage(
        "agent_templates",
        "Agent templates",
        "Ready-made AI agents to start from.",
        "/app/designer/voice-agents/templates",
    ),
    NavPage(
        "workflows",
        "Workflows",
        "Automations that run when something happens. Flows, automations.",
        "/app/designer/workflows",
    ),
    NavPage(
        "campaigns",
        "Campaigns",
        "Outbound calling campaigns. Dialling lists, outreach.",
        "/app/designer/campaigns",
        "/(app)/campaigns",
    ),
    NavPage(
        "new_campaign",
        "New campaign",
        "Start a new outbound campaign.",
        "/app/designer/campaigns/new",
    ),
    NavPage(
        "api_keys",
        "API keys",
        "Keys for the developer API. Developer, tokens.",
        "/app/developer/api-keys",
    ),
    NavPage(
        "webhooks",
        "Webhooks",
        "Send events to your own systems. Developer, callbacks.",
        "/app/developer/webhooks",
    ),
    NavPage(
        "settings",
        "Settings",
        "The settings hub.",
        "/app/settings",
        "/(app)/settings",
    ),
    NavPage(
        "settings_organisation",
        "Organisation settings",
        "Your organisation's name, time zone and details. Company.",
        "/app/settings/organisation",
    ),
    NavPage(
        "settings_team",
        "Team",
        "People in your organisation, roles and invites. Users, staff, members.",
        "/app/settings/team",
        "/(app)/(tabs)/team",
    ),
    NavPage(
        "settings_security",
        "Security settings",
        "Passwords, two-step sign-in, sessions. MFA, 2FA.",
        "/app/settings/security",
        "/(app)/settings/security",
    ),
    NavPage(
        "settings_identity_check",
        "Identity check",
        "Whether agents check who a customer is, and how: a code by text, their "
        "customer number or their phone number. Verification, OTP, KYC.",
        "/app/settings/identity-check",
    ),
    NavPage(
        "settings_contact_centres",
        "Contact centres",
        "Your contact centres, hours and queues setup. Business hours.",
        "/app/settings/contact-centres",
    ),
    NavPage(
        "settings_telephony",
        "Telephony",
        "Phone numbers and call routing. Numbers, SIP, trunks.",
        "/app/settings/telephony",
    ),
    NavPage(
        "settings_messaging",
        "Messaging",
        "WhatsApp, SMS and email channels.",
        "/app/settings/messaging",
    ),
    NavPage(
        "settings_integrations",
        "Integrations",
        "Connect your CRM, your help desk and your own systems. HubSpot, Zoho, MCP, "
        "OpenAPI, Freshdesk, ticket types.",
        "/app/settings/integrations",
    ),
    NavPage(
        "settings_connected_apps",
        "Connected apps",
        "AI apps that can use Kora, such as Claude, ChatGPT and Cursor. Allow or "
        "disconnect them.",
        "/app/settings/connected-apps",
    ),
    NavPage(
        "billing",
        "Billing",
        "Credits, invoices, plan and usage. Payments, top up, subscription.",
        "/app/settings/billing",
        "/(app)/(tabs)/billing",
    ),
    NavPage(
        "settings_compliance",
        "Compliance",
        "Recording, consent, retention and privacy rules. GDPR, data retention.",
        "/app/settings/compliance",
    ),
    NavPage(
        "settings_calls",
        "Call readiness",
        "Check your phone is ready to take calls: microphone, notifications.",
        None,
        "/(app)/settings/calls",
    ),
    NavPage(
        "settings_notifications",
        "Notification settings",
        "Choose which alerts you get and how.",
        None,
        "/(app)/settings/notifications",
    ),
    NavPage(
        "about_app",
        "About the app",
        "App version and licences.",
        None,
        "/(app)/settings/about",
    ),
)

# Routes that exist but are not somewhere to "take me": each says why.
WEB_EXCLUDED: tuple[Excluded, ...] = (
    Excluded(
        "/app/settings/integrations/crm", "Only reached when a CRM sign-in finishes."
    ),
    Excluded("/app/activity", "Redirects to Conversations."),
    Excluded("/app/designer", "Redirects to Workflows."),
    Excluded("/app/developer", "Redirects to Webhooks."),
    Excluded("/app/workspace", "Redirects to the Escalation desk."),
    Excluded("/app/[section]", "Placeholder for sections still being built."),
    Excluded("/app/[section]/[id]", "Placeholder for sections still being built."),
    Excluded(
        "/app/[section]/[id]/[...rest]", "Placeholder for sections still being built."
    ),
    Excluded("/app/customers/[id]", "A record: Kora opens it with open_record."),
    Excluded("/app/interactions/[id]", "A record: Kora opens it with open_record."),
    Excluded("/app/supervisor/agents/[id]", "A record: open_record."),
    Excluded("/app/supervisor/queues/[id]", "A record: open_record."),
    Excluded("/app/supervisor/approvals/[id]", "A record: open_record."),
    Excluded("/app/supervisor/qa-studio/[id]", "A record: open_record."),
    Excluded("/app/supervisor/intervene/[id]", "Only reached from a live call."),
    Excluded("/app/designer/voice-agents/[id]", "A record: open_record."),
    Excluded("/app/designer/campaigns/[id]", "A record: open_record."),
    Excluded("/app/designer/workflows/[id]", "A record: open_record."),
    Excluded("/app/designer/workflows/[id]/runs", "Reached from a workflow."),
)

MOBILE_EXCLUDED: tuple[Excluded, ...] = (
    Excluded("/(app)/ask-sheet", "Ask Kora's own sheet."),
    Excluded("/(app)/start", "First-run start screen."),
    Excluded("/(app)/settings/billing", "Reached from Settings; same page as Billing."),
    Excluded("/(app)/settings/team", "Reached from Settings; same page as Team."),
    Excluded("/(app)/notifications", "Same as the Alerts tab."),
    Excluded("/(app)/call/[sessionId]", "Only reached from a call."),
    Excluded("/(app)/intervention/[id]", "Only reached from a live call."),
    Excluded("/(app)/wrap-up/[interactionId]", "Only reached after a call."),
    Excluded("/(app)/agents/[id]", "A record: open_record."),
    Excluded("/(app)/approvals/[id]", "A record: open_record."),
    Excluded("/(app)/campaigns/[id]", "A record: open_record."),
    Excluded("/(app)/conversations/[id]", "A record: open_record."),
    Excluded("/(app)/conversations/[id]/thread", "Part of a conversation."),
    Excluded("/(app)/customers/[id]", "A record: open_record."),
    Excluded("/(app)/floor/agents/[id]", "A record: open_record."),
    Excluded("/(app)/floor/queues/[id]", "A record: open_record."),
    Excluded("/(app)/quality/[id]", "A record: open_record."),
)


def navigation_json() -> dict:
    return {
        "navigation": [asdict(page) for page in NAVIGATION],
        "web_excluded": [asdict(item) for item in WEB_EXCLUDED],
        "mobile_excluded": [asdict(item) for item in MOBILE_EXCLUDED],
    }

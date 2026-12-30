"""The endpoints in the public API reference.

An endpoint is published only when it is listed here. ``LEFT_OUT`` records the
ones an API key can reach that we chose not to document, and why.
"""

from dataclasses import dataclass

from apps.common.permissions import Permission

WORKSPACE = "/{organisation_id}"

INTERACTIONS = f"{WORKSPACE}/interactions"
CAMPAIGNS = f"{WORKSPACE}/campaigns"
CALLBACKS = f"{CAMPAIGNS}/callbacks"

VOICE_AGENTS = f"{WORKSPACE}/voice-agents"
ENDPOINTS = f"{WORKSPACE}/developers/webhook-endpoints"

ONE_INTERACTION = INTERACTIONS + "/{interaction_id}"
ONE_CAMPAIGN = CAMPAIGNS + "/{campaign_id}"
ONE_ENDPOINT = ENDPOINTS + "/{endpoint_id}"
ONE_IMPORT = ONE_CAMPAIGN + "/audience/imports/{import_id}"


@dataclass(frozen=True)
class PublicOperation:
    method: str
    path: str
    operation_id: str
    tag: str
    title: str
    description: str
    # None: the endpoint is public and needs no key.
    scope: str | None = None


TAGS: dict[str, str] = {
    "Interactions": "Calls and conversations, with their timeline, summary, "
    "transcripts and recordings.",
    "Customers": "The people your workspace has spoken to.",
    "Support cases": "Cases opened during or after a conversation.",
    "Campaigns": "Outbound calling campaigns: progress, results and run control.",
    "Callbacks": "Ask Kora to call a customer back.",
    "Voice agents": "The AI agents in your workspace.",
    "Voice channels": "The numbers Kora can call from.",
    "Webhook endpoints": "Where Kora sends your workspace's events.",
    "Pricing": "Plans and credit rates. These endpoints need no API key.",
}

OPERATIONS: tuple[PublicOperation, ...] = (
    # --- Interactions -------------------------------------------------------
    PublicOperation(
        "get",
        INTERACTIONS,
        "listInteractions",
        "Interactions",
        "List interactions",
        "Returns your workspace's interactions, newest first. Combine the "
        "filters to narrow the list.",
        Permission.INTERACTIONS_READ,
    ),
    PublicOperation(
        "get",
        f"{INTERACTIONS}/export",
        "exportInteractions",
        "Interactions",
        "Export interactions",
        "Returns up to 5,000 interactions in one response, as JSON or CSV. "
        "Sample data is never included. For more than 5,000, split the period "
        "with `date_from` and `date_to`.",
        Permission.INTERACTIONS_READ,
    ),
    PublicOperation(
        "get",
        ONE_INTERACTION,
        "getInteraction",
        "Interactions",
        "Retrieve an interaction",
        "Returns one interaction.",
        Permission.INTERACTIONS_READ,
    ),
    PublicOperation(
        "get",
        f"{ONE_INTERACTION}/timeline",
        "getInteractionTimeline",
        "Interactions",
        "Retrieve the timeline",
        "Returns everything that happened, in order: AI decisions, tool calls, "
        "handovers to people and supervisor activity. Secrets are removed.",
        Permission.INTERACTIONS_READ,
    ),
    PublicOperation(
        "get",
        f"{ONE_INTERACTION}/summary",
        "getInteractionSummary",
        "Interactions",
        "Retrieve the summary",
        "Returns the AI summary written after the conversation ends. Before it "
        "is ready you get `version: 0` and `status: pending`, not an error. "
        "Listen for `interaction.ai_enrichment_completed` to know when to read it.",
        Permission.INTERACTIONS_READ,
    ),
    PublicOperation(
        "get",
        f"{ONE_INTERACTION}/tools",
        "listInteractionTools",
        "Interactions",
        "List tool calls",
        "Returns the tools the AI agent used in this interaction and what they "
        "returned.",
        Permission.INTERACTIONS_READ,
    ),
    PublicOperation(
        "get",
        f"{ONE_INTERACTION}/transcripts",
        "listInteractionTranscripts",
        "Interactions",
        "List transcripts",
        "Returns the transcripts, as plain text and turn by turn. A transcript "
        "is available until its retention date.",
        Permission.INTERACTIONS_RECORD,
    ),
    PublicOperation(
        "get",
        f"{ONE_INTERACTION}/recordings",
        "listInteractionRecordings",
        "Interactions",
        "List recordings",
        "Returns the call recordings. To get the audio, request a playback link "
        "for a recording.",
        Permission.INTERACTIONS_RECORD,
    ),
    PublicOperation(
        "get",
        ONE_INTERACTION + "/recordings/{recording_id}/playback",
        "getRecordingPlayback",
        "Interactions",
        "Get a playback link",
        "Returns a temporary link to the audio file. The link works for 15 "
        "minutes and needs no API key, so treat it as a secret. Returns `404` "
        "while the recording is still being saved.",
        Permission.INTERACTIONS_RECORD,
    ),
    # --- Customers ----------------------------------------------------------
    PublicOperation(
        "get",
        f"{WORKSPACE}/customers",
        "listCustomers",
        "Customers",
        "List customers",
        "Returns your workspace's customers.",
        Permission.INTERACTIONS_READ,
    ),
    PublicOperation(
        "get",
        WORKSPACE + "/customers/{customer_id}",
        "getCustomer",
        "Customers",
        "Retrieve a customer",
        "Returns one customer with their identifiers. Phone numbers and email "
        "addresses are masked.",
        Permission.INTERACTIONS_READ,
    ),
    # --- Support cases ------------------------------------------------------
    PublicOperation(
        "get",
        f"{WORKSPACE}/support-cases",
        "listSupportCases",
        "Support cases",
        "List support cases",
        "Returns your workspace's support cases.",
        Permission.INTERACTIONS_READ,
    ),
    PublicOperation(
        "get",
        WORKSPACE + "/support-cases/{case_id}",
        "getSupportCase",
        "Support cases",
        "Retrieve a support case",
        "Returns one support case.",
        Permission.INTERACTIONS_READ,
    ),
    # --- Campaigns ----------------------------------------------------------
    PublicOperation(
        "get",
        CAMPAIGNS,
        "listCampaigns",
        "Campaigns",
        "List campaigns",
        "Returns your workspace's campaigns, newest first.",
        Permission.CAMPAIGNS_READ,
    ),
    PublicOperation(
        "get",
        ONE_CAMPAIGN,
        "getCampaign",
        "Campaigns",
        "Retrieve a campaign",
        "Returns one campaign with its schedule, limits and status.",
        Permission.CAMPAIGNS_READ,
    ),
    PublicOperation(
        "get",
        f"{ONE_CAMPAIGN}/preview",
        "previewCampaign",
        "Campaigns",
        "Check a campaign",
        "Runs the checks a campaign must pass before it can be approved or "
        "started, and forecasts its cost. Nothing is changed or charged.",
        Permission.CAMPAIGNS_READ,
    ),
    PublicOperation(
        "get",
        f"{ONE_CAMPAIGN}/estimate",
        "estimateCampaign",
        "Campaigns",
        "Estimate the cost",
        "Returns the expected and highest cost in credits and naira, and which "
        "time zones are inside contact hours right now.",
        Permission.CAMPAIGNS_READ,
    ),
    PublicOperation(
        "post",
        f"{ONE_CAMPAIGN}/start",
        "startCampaign",
        "Campaigns",
        "Start a campaign",
        "Starts calling. The campaign must be `approved` or `scheduled`, inside "
        "its schedule, and pass every check. **This places real calls and uses "
        "credits.** Otherwise it returns `400` with the reasons.",
        Permission.CAMPAIGNS_RUN,
    ),
    PublicOperation(
        "post",
        f"{ONE_CAMPAIGN}/pause",
        "pauseCampaign",
        "Campaigns",
        "Pause a campaign",
        "Stops new calls from a `running` campaign.",
        Permission.CAMPAIGNS_RUN,
    ),
    PublicOperation(
        "post",
        f"{ONE_CAMPAIGN}/resume",
        "resumeCampaign",
        "Campaigns",
        "Resume a campaign",
        "Continues calling from a `paused` campaign.",
        Permission.CAMPAIGNS_RUN,
    ),
    PublicOperation(
        "post",
        f"{ONE_CAMPAIGN}/complete",
        "completeCampaign",
        "Campaigns",
        "Finish a campaign",
        "Ends a campaign for good, even if some contacts were not called. "
        "Calling this on a finished or cancelled campaign changes nothing.",
        Permission.CAMPAIGNS_RUN,
    ),
    PublicOperation(
        "get",
        f"{ONE_CAMPAIGN}/funnel",
        "getCampaignFunnel",
        "Campaigns",
        "Retrieve results",
        "Returns how many contacts were called, reached and resolved, with "
        "breakdowns by outcome and by attempt status.",
        Permission.CAMPAIGNS_READ,
    ),
    PublicOperation(
        "get",
        f"{ONE_CAMPAIGN}/metrics",
        "listCampaignMetrics",
        "Campaigns",
        "List call counts",
        "Returns call counts for each period of the campaign.",
        Permission.CAMPAIGNS_READ,
    ),
    PublicOperation(
        "get",
        f"{ONE_CAMPAIGN}/attempts",
        "listCampaignAttempts",
        "Campaigns",
        "List call attempts",
        "Returns the calls this campaign has tried. Use `interaction_id` to read "
        "the conversation.",
        Permission.CAMPAIGNS_READ,
    ),
    PublicOperation(
        "get",
        f"{ONE_CAMPAIGN}/audiences",
        "listCampaignAudiences",
        "Campaigns",
        "List audiences",
        "Returns the contact lists added to a campaign.",
        Permission.CAMPAIGNS_READ,
    ),
    PublicOperation(
        "get",
        f"{ONE_CAMPAIGN}/contacts",
        "listCampaignContacts",
        "Campaigns",
        "List contacts",
        "Returns the people in a campaign.",
        Permission.CAMPAIGNS_READ,
    ),
    PublicOperation(
        "get",
        ONE_CAMPAIGN + "/contacts/{contact_id}",
        "getCampaignContact",
        "Campaigns",
        "Retrieve a contact",
        "Returns one contact with every call attempt made to them.",
        Permission.CAMPAIGNS_READ,
    ),
    # --- Callbacks ----------------------------------------------------------
    PublicOperation(
        "get",
        CALLBACKS,
        "listCallbacks",
        "Callbacks",
        "List callbacks",
        "Returns your workspace's callbacks, newest first.",
        Permission.CALLBACKS_READ,
    ),
    PublicOperation(
        "post",
        CALLBACKS,
        "createCallback",
        "Callbacks",
        "Request a callback",
        "Asks Kora to call a customer. Send either an `interaction_id`, to use "
        "that conversation's number and voice channel, or both `phone_number` and "
        "`channel_connection_id`. Without a `preferred_at` in the future, the "
        "call is placed as soon as possible.\n\nA number that isn't part of the "
        "conversation you send is only called between 09:00 and 17:00 in the "
        "contact centre's time zone. Outside those hours, `preferred_at` moves to "
        "the next opening.\n\n**This places a real call and uses credits.**",
        Permission.CALLBACKS_CREATE,
    ),
    PublicOperation(
        "post",
        CALLBACKS + "/{callback_id}/cancel",
        "cancelCallback",
        "Callbacks",
        "Cancel a callback",
        "Cancels a callback that has not finished. Cancelling one that is "
        "already completed or cancelled changes nothing and returns it as is.",
        Permission.CALLBACKS_CREATE,
    ),
    # --- Voice agents and channels -------------------------------------------
    PublicOperation(
        "get",
        VOICE_AGENTS,
        "listVoiceAgents",
        "Voice agents",
        "List voice agents",
        "Returns your workspace's voice agents by name. Their instructions and "
        "settings are never included.",
        Permission.VOICE_AGENTS_READ,
    ),
    PublicOperation(
        "get",
        VOICE_AGENTS + "/{agent_id}",
        "getVoiceAgent",
        "Voice agents",
        "Retrieve a voice agent",
        "Returns one voice agent, without its instructions or settings.",
        Permission.VOICE_AGENTS_READ,
    ),
    PublicOperation(
        "get",
        f"{WORKSPACE}/voice-channels",
        "listVoiceChannels",
        "Voice channels",
        "List voice channels",
        "Returns the numbers Kora can call from. Use the `id` as the "
        "`channel_connection_id` of a callback.",
        Permission.CALLBACKS_READ,
    ),
    # --- Webhook endpoints ----------------------------------------------------
    PublicOperation(
        "get",
        ENDPOINTS,
        "listWebhookEndpoints",
        "Webhook endpoints",
        "List endpoints",
        "Returns the addresses that receive your workspace's events.",
        Permission.WEBHOOKS_MANAGE,
    ),
    PublicOperation(
        "post",
        ENDPOINTS,
        "createWebhookEndpoint",
        "Webhook endpoints",
        "Add an endpoint",
        "Starts sending events to an `https` address. **Events carry data about your "
        "workspace, so only add an address you control.**",
        Permission.WEBHOOKS_MANAGE,
    ),
    PublicOperation(
        "patch",
        ONE_ENDPOINT,
        "updateWebhookEndpoint",
        "Webhook endpoints",
        "Change an endpoint",
        "Changes only the fields you send. Set `disabled` to `true` to pause it.",
        Permission.WEBHOOKS_MANAGE,
    ),
    PublicOperation(
        "delete",
        ONE_ENDPOINT,
        "deleteWebhookEndpoint",
        "Webhook endpoints",
        "Delete an endpoint",
        "Stops sending events to the address, for good.",
        Permission.WEBHOOKS_MANAGE,
    ),
    PublicOperation(
        "get",
        f"{ONE_ENDPOINT}/secret",
        "getWebhookSecret",
        "Webhook endpoints",
        "Get the signing secret",
        "Returns the secret used to check that an event came from Kora.",
        Permission.WEBHOOKS_MANAGE,
    ),
    PublicOperation(
        "post",
        f"{ONE_ENDPOINT}/secret/rotate",
        "rotateWebhookSecret",
        "Webhook endpoints",
        "Replace the signing secret",
        "Returns a new secret. Kora signs with both the old and the new one for 24 "
        "hours, so you can switch without missing an event.",
        Permission.WEBHOOKS_MANAGE,
    ),
    PublicOperation(
        "post",
        f"{ONE_ENDPOINT}/test",
        "sendWebhookTest",
        "Webhook endpoints",
        "Send a test event",
        "Sends an example of one event to the endpoint.",
        Permission.WEBHOOKS_MANAGE,
    ),
    PublicOperation(
        "get",
        f"{ONE_ENDPOINT}/deliveries",
        "listWebhookDeliveries",
        "Webhook endpoints",
        "List deliveries",
        "Returns the latest 50 deliveries to the endpoint and how your server replied.",
        Permission.WEBHOOKS_MANAGE,
    ),
    PublicOperation(
        "post",
        ONE_ENDPOINT + "/deliveries/{message_id}/retry",
        "retryWebhookDelivery",
        "Webhook endpoints",
        "Send a delivery again",
        "Sends the same event to the endpoint once more.",
        Permission.WEBHOOKS_MANAGE,
    ),
    # --- Pricing ------------------------------------------------------------
    PublicOperation(
        "get",
        "/plans",
        "listPlans",
        "Pricing",
        "List plans",
        "Returns the plans you can subscribe to.",
    ),
    PublicOperation(
        "get",
        "/rate-card",
        "getRateCard",
        "Pricing",
        "Retrieve the rate card",
        "Returns what a credit costs and what each activity uses.",
    ),
)

_CONSOLE_VIEW = "Built for a console screen; its shape follows that screen."
_IMPORTER = "Part of the console's CSV importer, which a key cannot start."
_REVIEWERS = "Shows a person's own reviews, so it is always empty for a key."
_PERSON = "Belongs to the signed-in person, and a key is not a person."

LEFT_OUT: dict[tuple[str, str], str] = {
    ("get", f"{WORKSPACE}/notifications"): _PERSON,
    ("get", f"{WORKSPACE}/notifications/preferences"): _PERSON,
    ("get", f"{WORKSPACE}/integrations/tool-labels"): _CONSOLE_VIEW,
    ("get", f"{WORKSPACE}/tickets"): _CONSOLE_VIEW,
    ("get", f"{WORKSPACE}/crm"): _CONSOLE_VIEW,
    ("get", f"{WORKSPACE}/customers/identity-check"): _CONSOLE_VIEW,
    ("get", f"{CAMPAIGNS}/board"): _CONSOLE_VIEW,
    ("get", f"{CAMPAIGNS}/audience-template"): _IMPORTER,
    ("get", f"{CAMPAIGNS}/audience-template.csv"): _IMPORTER,
    ("get", ONE_IMPORT): _IMPORTER,
    ("get", f"{ONE_IMPORT}/errors.csv"): _IMPORTER,
    ("get", f"{INTERACTIONS}/quality"): _REVIEWERS,
    ("get", INTERACTIONS + "/quality/{evaluation_id}"): _REVIEWERS,
    ("post", INTERACTIONS + "/quality/{evaluation_id}/notes"): _REVIEWERS,
    ("post", INTERACTIONS + "/quality/{evaluation_id}/ack"): _REVIEWERS,
    ("post", INTERACTIONS + "/quality/{evaluation_id}/retry"): _REVIEWERS,
    (
        "post",
        WORKSPACE + "/customers/{customer_id}/identifiers/{identifier_id}/reveal",
    ): "Unmasks personal data; meant for a named person whose access is audited.",
}

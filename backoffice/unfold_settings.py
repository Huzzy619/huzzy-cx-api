"""django-unfold configuration (imported into config.settings.base as UNFOLD).

Must stay import-safe at settings time: no model imports, only lazy URLs and
dotted-path / callable references.
"""

from django.templatetags.static import static
from django.urls import reverse_lazy
from django.utils.translation import gettext_lazy as _

from backoffice.permissions import can_view, has_any_perm, is_staff, is_superuser
from backoffice.sections.catalog import SECTIONS


def _model_item(title, icon, label: str) -> dict:
    """Sidebar item for ``app_label.modelname``, gated on its view permission."""

    app_label, model_name = label.split(".")
    return {
        "title": title,
        "icon": icon,
        "link": reverse_lazy(f"admin:{app_label}_{model_name}_changelist"),
        "permission": can_view(label),
    }


def _changelist(label: str):
    app_label, model_name = label.split(".")
    return reverse_lazy(f"admin:{app_label}_{model_name}_changelist")


def _tab(title, label: str) -> dict:
    return {"title": title, "link": _changelist(label), "permission": can_view(label)}


_console_perm = has_any_perm(
    "organisations.view_organisation", "interactions.view_interaction"
)

SIDEBAR_NAVIGATION = [
    {
        "title": _("Overview"),
        "separator": False,
        "items": [
            {
                "title": _("Dashboard"),
                "icon": "space_dashboard",
                "link": reverse_lazy("admin:index"),
                "permission": is_staff,
            },
            *[
                {
                    "title": section.nav_label,
                    "icon": section.icon,
                    "link": section.link,
                    "permission": can_view(*section.view_models),
                }
                for section in SECTIONS
            ],
        ],
    },
    {
        "title": _("Consoles"),
        "separator": True,
        "collapsible": False,
        "items": [
            {
                "title": _("Org Console"),
                "icon": "travel_explore",
                "link": reverse_lazy("dcr_org_console:index"),
                "permission": is_staff,
            },
            {
                "title": _("Platform Health"),
                "icon": "monitor_heart",
                "link": reverse_lazy("dcr_platform_health:index"),
                "permission": is_staff,
                "badge": "backoffice.badges.outbox_problems",
                "badge_variant": "danger",
            },
            {
                "title": _("Billing Ops"),
                "icon": "account_balance_wallet",
                "link": reverse_lazy("dcr_billing_ops:index"),
                "permission": is_staff,
                "badge": "backoffice.badges.unresolved_provider_logs",
                "badge_variant": "warning",
            },
            {
                "title": _("Telephony Ops"),
                "icon": "settings_phone",
                "link": reverse_lazy("dcr_telephony_ops:index"),
                "permission": is_staff,
                "badge": "backoffice.badges.trunk_problems",
                "badge_variant": "danger",
            },
            {
                "title": _("Integrations Ops"),
                "icon": "cable",
                "link": reverse_lazy("dcr_integrations_ops:index"),
                "permission": is_staff,
                "badge": "backoffice.badges.integration_errors",
                "badge_variant": "danger",
            },
        ],
    },
    {
        "title": _("Control Room"),
        "separator": True,
        "collapsible": True,
        "items": [
            {
                "title": _("Control Room hub"),
                "icon": "dashboard_customize",
                "link": reverse_lazy("dj_control_room:index"),
                "permission": is_staff,
            },
            {
                "title": _("Celery"),
                "icon": "schedule",
                "link": reverse_lazy("dj_celery_panel:index"),
                "permission": is_superuser,
            },
            {
                "title": _("Redis"),
                "icon": "memory",
                "link": reverse_lazy("dj_redis_panel:index"),
                "permission": is_superuser,
            },
            {
                "title": _("Cache"),
                "icon": "cached",
                "link": reverse_lazy("dj_cache_panel:index"),
                "permission": is_superuser,
            },
        ],
    },
    {
        "title": _("Tenancy & Identity"),
        "separator": True,
        "collapsible": True,
        "items": [
            _model_item(_("Organisations"), "domain", "organisations.organisation"),
            _model_item(_("Users"), "person", "identity.user"),
            _model_item(_("Memberships"), "badge", "identity.organisationmembership"),
            _model_item(_("Sessions"), "key", "identity.usersessiontoken"),
            _model_item(_("Groups"), "group", "auth.group"),
        ],
    },
    {
        "title": _("Contact Centre"),
        "separator": True,
        "collapsible": True,
        "items": [
            _model_item(
                _("Contact centres"), "apartment", "contact_centres.contactcentre"
            ),
            _model_item(_("Queues"), "queue", "contact_centres.queue"),
            _model_item(
                _("Channel connections"),
                "settings_input_antenna",
                "contact_centres.channelconnection",
            ),
            _model_item(_("Teams"), "diversity_3", "workforce.team"),
            _model_item(_("Agent profiles"), "support_agent", "workforce.agentprofile"),
            _model_item(_("Skills"), "psychology", "workforce.agentskill"),
            _model_item(_("Agent activity"), "timeline", "workforce.agentactivity"),
            _model_item(
                _("Queue memberships"), "low_priority", "agents.agentqueuemembership"
            ),
            _model_item(
                _("Supervisor interventions"),
                "visibility",
                "agents.supervisorintervention",
            ),
            _model_item(_("Customers"), "contacts", "customers.customer"),
        ],
    },
    {
        "title": _("Interactions"),
        "separator": True,
        "collapsible": True,
        "items": [
            _model_item(_("Interactions"), "forum", "interactions.interaction"),
            _model_item(
                _("AI summaries"), "summarize", "interactions.interactionsummary"
            ),
            _model_item(_("Recordings"), "mic", "interactions.callrecording"),
            _model_item(_("Transcripts"), "subject", "interactions.calltranscript"),
            _model_item(
                _("Quality evaluations"), "grading", "interactions.qualityevaluation"
            ),
            _model_item(
                _("Post-call jobs"), "conveyor_belt", "interactions.postcallpipelinejob"
            ),
            _model_item(_("Routing attempts"), "alt_route", "routing.routingattempt"),
        ],
    },
    {
        "title": _("Voice & AI"),
        "separator": True,
        "collapsible": True,
        "items": [
            _model_item(_("Voice agents"), "smart_toy", "voice_agents.voiceagent"),
            _model_item(
                _("Agent versions"), "history", "voice_agents.voiceagentversion"
            ),
            _model_item(
                _("Agent templates"), "auto_stories", "activation.agenttemplate"
            ),
            _model_item(_("Agent starts"), "rocket_launch", "activation.agentstart"),
            _model_item(
                _("Home page agents"), "record_voice_over", "public_demo.demoagent"
            ),
            _model_item(_("Home page demo"), "tune", "public_demo.demosettings"),
            _model_item(_("Home page calls"), "call_log", "public_demo.democall"),
            _model_item(_("Voice sessions"), "graphic_eq", "voice_agents.voicesession"),
            _model_item(
                _("Voice tool calls"), "build", "voice_agents.voicetoolinvocation"
            ),
            _model_item(
                _("ID verification"),
                "verified_user",
                "voice_agents.identityverificationattempt",
            ),
            _model_item(
                _("Simulation runs"), "science", "voice_agents.cloudsimulationrun"
            ),
        ],
    },
    {
        "title": _("Telephony & Messaging"),
        "separator": True,
        "collapsible": True,
        "items": [
            _model_item(_("SIP trunks"), "settings_phone", "telephony.siptrunk"),
            _model_item(_("Inbound DIDs"), "dialpad", "telephony.inbounddid"),
            _model_item(
                _("WhatsApp voice"),
                "phone_in_talk",
                "telephony.whatsappvoiceconnection",
            ),
            _model_item(_("Messaging channels"), "chat", "messaging.messagingchannel"),
            _model_item(
                _("Conversations"), "chat_bubble", "messaging.conversationsession"
            ),
            _model_item(_("Messages"), "sms", "messaging.message"),
            _model_item(_("Message templates"), "article", "messaging.messagetemplate"),
        ],
    },
    {
        "title": _("Campaigns"),
        "separator": True,
        "collapsible": True,
        "items": [
            _model_item(_("Campaigns"), "campaign", "campaigns.outboundcampaign"),
            _model_item(
                _("Campaign contacts"), "contact_phone", "campaigns.campaigncontact"
            ),
            _model_item(_("Dial attempts"), "phone_forwarded", "campaigns.dialattempt"),
            _model_item(_("Callbacks"), "phone_callback", "campaigns.callbackrequest"),
            _model_item(_("Suppression list"), "block", "campaigns.suppressionentry"),
            _model_item(
                _("Contact preferences"), "tune", "campaigns.contactpreference"
            ),
        ],
    },
    {
        "title": _("Billing"),
        "separator": True,
        "collapsible": True,
        "items": [
            _model_item(
                _("Payment intents"), "receipt_long", "billing.billingpaymentintent"
            ),
            _model_item(_("Credit wallets"), "wallet", "billing.orgcreditwallet"),
            _model_item(_("Credit ledger"), "menu_book", "billing.creditledgerentry"),
            _model_item(_("Lago links"), "link", "billing.billingcustomerlink"),
            _model_item(
                _("Usage emissions"), "query_stats", "billing.usageemissionaudit"
            ),
            _model_item(
                _("Payment methods"), "credit_card", "billing.paymentmethodref"
            ),
        ],
    },
    {
        "title": _("Integrations & Developer"),
        "separator": True,
        "collapsible": True,
        "items": [
            _model_item(_("Sources"), "hub", "integrations.integrationsource"),
            _model_item(
                _("Tool definitions"), "handyman", "integrations.tooldefinition"
            ),
            _model_item(_("Tool invocations"), "bolt", "integrations.toolinvocation"),
            _model_item(
                _("Support cases"), "confirmation_number", "integrations.supportcase"
            ),
            _model_item(_("Help desks"), "support", "tickets.helpdeskconnection"),
            _model_item(_("Ticket types"), "category", "tickets.tickettype"),
            _model_item(_("API keys"), "vpn_key", "developer.apikey"),
            _model_item(
                _("Service accounts"), "manage_accounts", "developer.serviceaccount"
            ),
            _model_item(_("Webhook health"), "webhook", "developer.webhookhealth"),
            _model_item(
                _("Webhook sends"), "outgoing_mail", "developer.webhooksendaudit"
            ),
        ],
    },
    {
        "title": _("Automation"),
        "separator": True,
        "collapsible": True,
        "items": [
            _model_item(_("Workflows"), "account_tree", "workflows.workflowdefinition"),
            _model_item(_("Workflow runs"), "play_circle", "workflows.workflowrun"),
            _model_item(
                _("High-risk actions"), "gpp_maybe", "actions.highriskactiondefinition"
            ),
            _model_item(_("Action requests"), "approval", "actions.actionrequest"),
            _model_item(
                _("Notification rules"),
                "notifications",
                "notifications.notificationrule",
            ),
            _model_item(
                _("Message log"), "mark_email_read", "notifications.messagelog"
            ),
        ],
    },
    {
        "title": _("Platform"),
        "separator": True,
        "collapsible": True,
        "items": [
            _model_item(_("Outbox events"), "outbox", "common.outboxevent"),
            _model_item(_("Provider logs"), "receipt", "common.providerlog"),
            _model_item(_("Audit trail"), "policy", "audit.auditevent"),
            _model_item(_("Security audit"), "shield_lock", "audit.securityauditevent"),
        ],
    },
]

TABS = [
    {
        "models": [
            "interactions.interaction",
            "interactions.interactionsummary",
            "interactions.callrecording",
            "interactions.calltranscript",
            "interactions.qualityevaluation",
        ],
        "items": [
            _tab(_("Interactions"), "interactions.interaction"),
            _tab(_("AI summaries"), "interactions.interactionsummary"),
            _tab(_("Recordings"), "interactions.callrecording"),
            _tab(_("Transcripts"), "interactions.calltranscript"),
            _tab(_("Quality"), "interactions.qualityevaluation"),
        ],
    },
    {
        "models": [
            "campaigns.outboundcampaign",
            "campaigns.campaigncontact",
            "campaigns.dialattempt",
            "campaigns.callbackrequest",
        ],
        "items": [
            _tab(_("Campaigns"), "campaigns.outboundcampaign"),
            _tab(_("Contacts"), "campaigns.campaigncontact"),
            _tab(_("Dial attempts"), "campaigns.dialattempt"),
            _tab(_("Callbacks"), "campaigns.callbackrequest"),
        ],
    },
    {
        "models": [
            "billing.billingpaymentintent",
            "billing.creditledgerentry",
            "billing.orgcreditwallet",
            "billing.billingcustomerlink",
            "billing.usageemissionaudit",
        ],
        "items": [
            _tab(_("Payment intents"), "billing.billingpaymentintent"),
            _tab(_("Ledger"), "billing.creditledgerentry"),
            _tab(_("Wallets"), "billing.orgcreditwallet"),
            _tab(_("Lago links"), "billing.billingcustomerlink"),
            _tab(_("Usage emissions"), "billing.usageemissionaudit"),
        ],
    },
    {
        "models": [
            "voice_agents.voiceagent",
            "voice_agents.voiceagentversion",
            "voice_agents.voicesession",
            "voice_agents.cloudsimulationrun",
        ],
        "items": [
            _tab(_("Agents"), "voice_agents.voiceagent"),
            _tab(_("Versions"), "voice_agents.voiceagentversion"),
            _tab(_("Sessions"), "voice_agents.voicesession"),
            _tab(_("Simulations"), "voice_agents.cloudsimulationrun"),
        ],
    },
    {
        "models": [
            "integrations.integrationsource",
            "integrations.tooldefinition",
            "integrations.toolinvocation",
        ],
        "items": [
            _tab(_("Sources"), "integrations.integrationsource"),
            _tab(_("Tools"), "integrations.tooldefinition"),
            _tab(_("Invocations"), "integrations.toolinvocation"),
        ],
    },
    {
        "models": [
            "common.outboxevent",
            "common.providerlog",
            "developer.webhooksendaudit",
            "developer.webhookhealth",
        ],
        "items": [
            _tab(_("Outbox"), "common.outboxevent"),
            _tab(_("Provider logs"), "common.providerlog"),
            _tab(_("Webhook sends"), "developer.webhooksendaudit"),
            _tab(_("Webhook health"), "developer.webhookhealth"),
        ],
    },
]

UNFOLD = {
    "LOGIN": {"form": "apps.identity.forms.LimitedAdminSignInForm"},
    "SITE_TITLE": "Kora CX Admin",
    "SITE_HEADER": "Kora CX Control Center",
    "SITE_SUBHEADER": "Contact centre operations",
    "SITE_SYMBOL": "support_agent",
    "SITE_URL": "/admin/",
    "SHOW_HISTORY": True,
    "SHOW_VIEW_ON_SITE": False,
    "SHOW_BACK_BUTTON": True,
    "ENVIRONMENT": "backoffice.dashboard.environment_callback",
    "ENVIRONMENT_TITLE_PREFIX": "backoffice.dashboard.environment_title_prefix",
    "DASHBOARD_CALLBACK": "backoffice.dashboard.dashboard_callback",
    "STYLES": [lambda request: static("backoffice/css/backoffice.css")],
    "SITE_DROPDOWN": [
        {
            "icon": "space_dashboard",
            "title": _("Dashboard"),
            "link": reverse_lazy("admin:index"),
        },
        {
            "icon": "travel_explore",
            "title": _("Org Console"),
            "link": reverse_lazy("dcr_org_console:index"),
        },
        {
            "icon": "monitor_heart",
            "title": _("Platform Health"),
            "link": reverse_lazy("dcr_platform_health:index"),
        },
        {
            "icon": "dashboard_customize",
            "title": _("Control Room hub"),
            "link": reverse_lazy("dj_control_room:index"),
        },
    ],
    "COLORS": {
        "primary": {
            "50": "oklch(96.2% .018 272.314)",
            "100": "oklch(93% .034 272.788)",
            "200": "oklch(87% .065 274.039)",
            "300": "oklch(78.5% .115 274.713)",
            "400": "oklch(67.3% .182 276.935)",
            "500": "oklch(58.5% .233 277.117)",
            "600": "oklch(51.1% .262 276.966)",
            "700": "oklch(45.7% .24 277.023)",
            "800": "oklch(39.8% .195 277.366)",
            "900": "oklch(35.9% .144 278.697)",
            "950": "oklch(25.7% .09 281.288)",
        },
    },
    "COMMAND": {
        "search_models": True,
        "show_history": True,
    },
    "SIDEBAR": {
        "show_search": True,
        "command_search": True,
        "show_all_applications": True,
        "navigation": SIDEBAR_NAVIGATION,
    },
    "TABS": TABS,
}

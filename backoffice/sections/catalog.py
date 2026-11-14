"""Section metadata, import-safe from settings (no models, no builders)."""

from __future__ import annotations

from dataclasses import dataclass

from django.urls import reverse_lazy


@dataclass(frozen=True, slots=True)
class SectionMeta:
    slug: str
    title: str
    nav_label: str
    subtitle: str
    icon: str
    # Any of these model view permissions unlocks the section.
    view_models: tuple[str, ...]

    @property
    def url_name(self) -> str:
        return f"backoffice-section-{self.slug}"

    @property
    def link(self):
        return reverse_lazy(self.url_name)


SECTIONS: tuple[SectionMeta, ...] = (
    SectionMeta(
        slug="interactions",
        title="Interactions & Routing",
        nav_label="Interactions",
        subtitle="Volume, answer and abandonment, routing outcomes, AI enrichment.",
        icon="forum",
        view_models=("interactions.interaction", "routing.routingattempt"),
    ),
    SectionMeta(
        slug="voice-ai",
        title="Voice Agents & AI",
        nav_label="Voice & AI",
        subtitle="Sessions, tool calls, identity verification, agent versions.",
        icon="smart_toy",
        view_models=("voice_agents.voicesession", "voice_agents.voiceagent"),
    ),
    SectionMeta(
        slug="telephony",
        title="Telephony & Messaging",
        nav_label="Telephony & Messaging",
        subtitle="Trunks, DIDs, WhatsApp voice, channels and message flow.",
        icon="call",
        view_models=("telephony.siptrunk", "messaging.message"),
    ),
    SectionMeta(
        slug="campaigns",
        title="Campaigns & Callbacks",
        nav_label="Campaigns",
        subtitle="Outbound campaigns, dial-attempt outcomes and callback requests.",
        icon="campaign",
        view_models=("campaigns.outboundcampaign", "campaigns.dialattempt"),
    ),
    SectionMeta(
        slug="billing",
        title="Billing",
        nav_label="Billing",
        subtitle="Payment intents, credit ledger flow and Lago link coverage.",
        icon="payments",
        view_models=("billing.billingpaymentintent", "billing.creditledgerentry"),
    ),
    SectionMeta(
        slug="integrations",
        title="Integrations & Developer",
        nav_label="Integrations",
        subtitle="Tool proxy health, API keys and outbound webhook delivery.",
        icon="hub",
        view_models=("integrations.toolinvocation", "developer.apikey"),
    ),
    SectionMeta(
        slug="workforce",
        title="Workforce & Identity",
        nav_label="Workforce",
        subtitle="Memberships by role, agent profiles and status, MFA adoption.",
        icon="groups",
        view_models=("identity.organisationmembership", "workforce.agentprofile"),
    ),
)

SECTIONS_BY_SLUG = {section.slug: section for section in SECTIONS}


def sections_nav(request, active_slug: str = "") -> list[dict]:
    """Sections the user may open, for the dashboard pill navigation."""
    from backoffice.permissions import can_view

    return [
        {
            "title": section.nav_label,
            "icon": section.icon,
            "link": section.link,
            "active": section.slug == active_slug,
        }
        for section in SECTIONS
        if can_view(*section.view_models)(request)
    ]

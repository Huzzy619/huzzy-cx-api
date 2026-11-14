"""Org console query helpers (kept out of views for unit testing)."""

from __future__ import annotations

from django.db.models import Q, QuerySet

from apps.billing.models import BillingCustomerLink, OrgCreditWallet
from apps.identity.models import OrganisationMembership
from apps.integrations.models import ToolInvocation
from apps.interactions.models import (
    CallRecording,
    CallTranscript,
    Interaction,
    InteractionEvent,
)
from apps.organisations.models import Organisation
from apps.routing.models import RoutingAttempt
from apps.telephony.models import InboundDid, SipTrunk
from apps.voice_agents.models import VoiceSession


def search_organisations(query: str = "", *, limit: int = 50) -> QuerySet[Organisation]:
    qs = Organisation.objects.all().order_by("slug")
    query = (query or "").strip()
    if not query:
        return qs[:limit]
    filters = Q(slug__icontains=query) | Q(name__icontains=query)
    try:
        from uuid import UUID

        filters |= Q(pk=UUID(query))
    except ValueError, TypeError:
        pass
    return qs.filter(filters)[:limit]


def organisation_snapshot(organisation: Organisation) -> dict:
    memberships = list(
        OrganisationMembership.objects.filter(organisation=organisation)
        .select_related("user")
        .order_by("role", "user__email")[:50]
    )
    wallet = OrgCreditWallet.objects.filter(organisation=organisation).first()
    billing_link = BillingCustomerLink.objects.filter(organisation=organisation).first()
    trunks = list(
        SipTrunk.objects.filter(organisation=organisation).order_by("-updated_at")[:20]
    )
    dids = list(
        InboundDid.objects.filter(organisation=organisation)
        .select_related("trunk")
        .order_by("e164")[:50]
    )
    interactions = list(
        Interaction.objects.filter(organisation=organisation).order_by("-created_at")[
            :20
        ]
    )
    return {
        "organisation": organisation,
        "memberships": memberships,
        "wallet": wallet,
        "billing_link": billing_link,
        "trunks": trunks,
        "dids": dids,
        "interactions": interactions,
        "membership_count": OrganisationMembership.objects.filter(
            organisation=organisation
        ).count(),
        "trunk_count": SipTrunk.objects.filter(organisation=organisation).count(),
        "did_count": InboundDid.objects.filter(organisation=organisation).count(),
        "interaction_count": Interaction.objects.filter(
            organisation=organisation
        ).count(),
    }


def find_interaction(query: str) -> Interaction | None:
    """Resolve an interaction by UUID or exact id string."""

    query = (query or "").strip()
    if not query:
        return None
    try:
        from uuid import UUID

        return (
            Interaction.objects.select_related("organisation", "customer", "queue")
            .filter(pk=UUID(query))
            .first()
        )
    except ValueError, TypeError:
        return None


def interaction_investigation(interaction: Interaction) -> dict:
    sessions = list(
        VoiceSession.objects.filter(interaction=interaction)
        .select_related("voice_agent_version")
        .order_by("-created_at")[:10]
    )
    routing = list(
        RoutingAttempt.objects.filter(interaction=interaction)
        .select_related("queue", "selected_agent")
        .order_by("-created_at")[:30]
    )
    tools = list(
        ToolInvocation.objects.filter(interaction=interaction)
        .select_related("tool")
        .order_by("-created_at")[:50]
    )
    events = list(
        InteractionEvent.objects.filter(interaction=interaction).order_by(
            "-received_at"
        )[:50]
    )
    recordings = list(
        CallRecording.objects.filter(interaction=interaction).order_by("-created_at")[
            :20
        ]
    )
    transcripts = list(
        CallTranscript.objects.filter(interaction=interaction).order_by("-created_at")[
            :20
        ]
    )
    return {
        "interaction": interaction,
        "organisation": interaction.organisation,
        "sessions": sessions,
        "routing_attempts": routing,
        "tool_invocations": tools,
        "events": events,
        "recordings": recordings,
        "transcripts": transcripts,
    }

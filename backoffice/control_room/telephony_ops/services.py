"""Telephony ops query helpers."""

from __future__ import annotations

from django.db.models import Q, QuerySet

from apps.organisations.models import Organisation
from apps.telephony.models import InboundDid, SipTrunk, WhatsAppVoiceConnection


def resolve_org(org_query: str = "") -> Organisation | None:
    org_query = (org_query or "").strip()
    if not org_query:
        return None
    filters = Q(slug__iexact=org_query) | Q(slug__icontains=org_query)
    try:
        from uuid import UUID

        filters |= Q(pk=UUID(org_query))
    except ValueError, TypeError:
        pass
    return Organisation.objects.filter(filters).order_by("slug").first()


def problem_trunks(
    *, org: Organisation | None = None, limit: int = 100
) -> QuerySet[SipTrunk]:
    qs = SipTrunk.objects.select_related("organisation").filter(
        Q(status=SipTrunk.Status.ERROR)
        | Q(status=SipTrunk.Status.PENDING)
        | ~Q(last_error="")
        | Q(connection_status__icontains="error")
        | Q(connection_status__icontains="fail")
    )
    if org is not None:
        qs = qs.filter(organisation=org)
    return qs.order_by("-updated_at")[:limit]


def search_trunks(
    query: str = "", *, org: Organisation | None = None, limit: int = 50
) -> QuerySet[SipTrunk]:
    qs = SipTrunk.objects.select_related("organisation").order_by("-updated_at")
    if org is not None:
        qs = qs.filter(organisation=org)
    query = (query or "").strip()
    if query:
        qs = qs.filter(
            Q(name__icontains=query)
            | Q(livekit_trunk_id__icontains=query)
            | Q(twilio_trunk_sid__icontains=query)
            | Q(organisation__slug__icontains=query)
        )
    return qs[:limit]


def search_dids(
    query: str = "", *, org: Organisation | None = None, limit: int = 50
) -> QuerySet[InboundDid]:
    qs = InboundDid.objects.select_related("organisation", "trunk").order_by("e164")
    if org is not None:
        qs = qs.filter(organisation=org)
    query = (query or "").strip()
    if query:
        qs = qs.filter(
            Q(e164__icontains=query) | Q(organisation__slug__icontains=query)
        )
    return qs[:limit]


def whatsapp_problems(
    *, org: Organisation | None = None, limit: int = 50
) -> QuerySet[WhatsAppVoiceConnection]:
    qs = WhatsAppVoiceConnection.objects.select_related("organisation").filter(
        Q(status=WhatsAppVoiceConnection.Status.ERROR)
        | Q(status=WhatsAppVoiceConnection.Status.PENDING)
    )
    if org is not None:
        qs = qs.filter(organisation=org)
    return qs.order_by("-updated_at")[:limit]


def telephony_metrics(*, org: Organisation | None = None) -> dict[str, int]:
    trunks = SipTrunk.objects.all()
    dids = InboundDid.objects.all()
    wa = WhatsAppVoiceConnection.objects.all()
    if org is not None:
        trunks = trunks.filter(organisation=org)
        dids = dids.filter(organisation=org)
        wa = wa.filter(organisation=org)
    return {
        "error_trunks": trunks.filter(status=SipTrunk.Status.ERROR).count(),
        "pending_trunks": trunks.filter(status=SipTrunk.Status.PENDING).count(),
        "active_dids": dids.filter(status=InboundDid.Status.ACTIVE).count(),
        "whatsapp_errors": wa.filter(
            status=WhatsAppVoiceConnection.Status.ERROR
        ).count(),
    }

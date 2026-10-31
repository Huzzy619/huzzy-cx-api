"""Campaign and callback API endpoints (agentic list dial).

Operators manage audiences and campaign lifecycle. Dial attempts are executed
by the campaign's specialized ``VoiceAgent``, not by human predictive dialling.
All lookups are scoped to the authenticated principal's organisation.
"""

from __future__ import annotations

from uuid import UUID

from django.shortcuts import get_object_or_404
from ninja import Router
from ninja.errors import HttpError

from apps.campaigns import services
from apps.campaigns.models import (
    CallbackRequest,
    CampaignAudience,
    CampaignContact,
    CampaignMetric,
    DialAttempt,
    OutboundCampaign,
    SuppressionEntry,
)
from apps.campaigns.schemas import (
    AudienceImport,
    AudienceRead,
    CallbackCancel,
    CallbackCreate,
    CallbackRead,
    CampaignContactRead,
    CampaignCreate,
    CampaignMetricRead,
    CampaignRead,
    DialAttemptRead,
    OptOutInput,
    PauseInput,
    ScheduleInput,
    SuppressionInput,
)
from apps.common.exceptions import KoraError
from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer
from apps.contact_centres.models import ChannelConnection, ContactCentre

router = Router(tags=["campaigns"], auth=UniversalAuthBearer())


def _organisation(request):
    from apps.organisations.models import Organisation

    return Organisation.objects.get(pk=request.auth.organisation_id)


def _get_campaign(request, campaign_id: UUID) -> OutboundCampaign:
    return get_object_or_404(
        OutboundCampaign.objects.select_related(
            "contact_centre", "channel_connection", "voice_agent"
        ).filter(organisation_id=request.auth.organisation_id),
        id=campaign_id,
    )


def _get_callback(request, callback_id: UUID) -> CallbackRequest:
    return get_object_or_404(
        CallbackRequest.objects.filter(
            organisation_id=request.auth.organisation_id
        ),
        id=callback_id,
    )


@router.get("", response=list[CampaignRead])
def list_campaigns(request, status: str | None = None):
    request.auth.require(Permission.CAMPAIGNS_READ)
    qs = OutboundCampaign.objects.filter(
        organisation_id=request.auth.organisation_id
    ).order_by("-created_at")
    if status:
        qs = qs.filter(status=status)
    return qs


@router.post("", response={201: CampaignRead})
def create_campaign(request, payload: CampaignCreate):
    request.auth.require(Permission.CAMPAIGNS_EDIT)
    org_id = request.auth.organisation_id
    contact_centre = get_object_or_404(
        ContactCentre.objects.filter(
            organisation_id=org_id, is_active=True
        ),
        id=payload.contact_centre_id,
    )
    channel_connection = get_object_or_404(
        ChannelConnection.objects.select_related("contact_centre").filter(
            organisation_id=org_id,
            status=ChannelConnection.Status.ACTIVE,
        ),
        id=payload.channel_connection_id,
    )
    from apps.voice_agents.models import VoiceAgent

    voice_agent = get_object_or_404(
        VoiceAgent.objects.filter(organisation_id=org_id),
        id=payload.voice_agent_id,
    )

    try:
        campaign = services.create_campaign(
            organisation=contact_centre.organisation,
            contact_centre=contact_centre,
            channel_connection=channel_connection,
            voice_agent=voice_agent,
            name=payload.name,
            description=payload.description,
            scheduled_start=payload.scheduled_start,
            scheduled_end=payload.scheduled_end,
            contact_hours_start=payload.contact_hours_start,
            contact_hours_end=payload.contact_hours_end,
            max_calls_per_minute=payload.max_calls_per_minute,
            max_concurrent_calls=payload.max_concurrent_calls,
            attempt_cap=payload.attempt_cap,
            retry_after_seconds=payload.retry_after_seconds,
            actor=request.auth,
        )
    except KoraError as exc:
        raise HttpError(exc.http_status, exc.message) from exc
    return 201, campaign


@router.get("/{campaign_id}", response=CampaignRead)
def get_campaign(request, campaign_id: UUID):
    request.auth.require(Permission.CAMPAIGNS_READ)
    return _get_campaign(request, campaign_id)


@router.post("/{campaign_id}/audiences", response={201: AudienceRead})
def import_audience(
    request, campaign_id: UUID, payload: AudienceImport
):
    campaign = _get_campaign(request, campaign_id)
    request.auth.require(Permission.CAMPAIGNS_EDIT)
    contacts = [
        {"phone_number": c.phone_number, "priority": c.priority}
        for c in payload.contacts
    ]
    try:
        audience = services.import_campaign_audience(
            campaign=campaign,
            name=payload.name,
            contacts=contacts,
            source_reference=payload.source_reference,
            actor=request.auth,
        )
    except KoraError as exc:
        raise HttpError(exc.http_status, exc.message) from exc
    return 201, audience


@router.get("/{campaign_id}/audiences", response=list[AudienceRead])
def list_audiences(request, campaign_id: UUID):
    request.auth.require(Permission.CAMPAIGNS_READ)
    campaign = _get_campaign(request, campaign_id)
    return CampaignAudience.objects.filter(campaign=campaign).order_by(
        "-created_at"
    )


@router.get("/{campaign_id}/contacts", response=list[CampaignContactRead])
def list_contacts(
    request, campaign_id: UUID, status: str | None = None, limit: int = 200
):
    request.auth.require(Permission.CAMPAIGNS_READ)
    campaign = _get_campaign(request, campaign_id)
    qs = CampaignContact.objects.filter(campaign=campaign).order_by(
        "priority", "created_at"
    )
    if status:
        qs = qs.filter(status=status)
    return qs[: min(limit, 1000)]


@router.get("/{campaign_id}/attempts", response=list[DialAttemptRead])
def list_attempts(
    request, campaign_id: UUID, status: str | None = None, limit: int = 200
):
    request.auth.require(Permission.CAMPAIGNS_READ)
    campaign = _get_campaign(request, campaign_id)
    qs = DialAttempt.objects.filter(campaign=campaign).order_by("-created_at")
    if status:
        qs = qs.filter(status=status)
    return qs[: min(limit, 1000)]


@router.get(
    "/{campaign_id}/metrics",
    response=list[CampaignMetricRead],
    summary="campaign metrics",
)
def get_metrics(request, campaign_id: UUID):
    request.auth.require(Permission.CAMPAIGNS_READ)
    campaign = _get_campaign(request, campaign_id)
    services.refresh_campaign_metrics(campaign)
    return CampaignMetric.objects.filter(campaign=campaign).order_by(
        "-period_start"
    )


def _transition(request, campaign_id: UUID, action):
    campaign = _get_campaign(request, campaign_id)
    try:
        return action(campaign=campaign, actor=request.auth)
    except KoraError as exc:
        raise HttpError(exc.http_status, exc.message) from exc


@router.post("/{campaign_id}/approve", response=CampaignRead)
def approve_campaign(request, campaign_id: UUID):
    request.auth.require(Permission.CAMPAIGNS_APPROVE)
    return _transition(request, campaign_id, services.approve_campaign)


@router.post("/{campaign_id}/schedule", response=CampaignRead)
def schedule_campaign(request, campaign_id: UUID, payload: ScheduleInput):
    request.auth.require(Permission.CAMPAIGNS_EDIT)
    campaign = _get_campaign(request, campaign_id)
    try:
        return services.schedule_campaign(
            campaign=campaign,
            scheduled_start=payload.scheduled_start,
            scheduled_end=payload.scheduled_end,
            actor=request.auth,
        )
    except KoraError as exc:
        raise HttpError(exc.http_status, exc.message) from exc


@router.post("/{campaign_id}/start", response=CampaignRead)
def start_campaign(request, campaign_id: UUID):
    request.auth.require(Permission.CAMPAIGNS_RUN)
    return _transition(request, campaign_id, services.start_campaign)


@router.post("/{campaign_id}/pause", response=CampaignRead)
def pause_campaign(request, campaign_id: UUID, payload: PauseInput):
    request.auth.require(Permission.CAMPAIGNS_RUN)
    campaign = _get_campaign(request, campaign_id)
    try:
        return services.pause_campaign(campaign=campaign, reason=payload.reason)
    except KoraError as exc:
        raise HttpError(exc.http_status, exc.message) from exc


@router.post("/{campaign_id}/resume", response=CampaignRead)
def resume_campaign(request, campaign_id: UUID):
    request.auth.require(Permission.CAMPAIGNS_RUN)
    campaign = _get_campaign(request, campaign_id)
    try:
        return services.resume_campaign(campaign=campaign)
    except KoraError as exc:
        raise HttpError(exc.http_status, exc.message) from exc


@router.post("/{campaign_id}/complete", response=CampaignRead)
def complete_campaign(request, campaign_id: UUID):
    request.auth.require(Permission.CAMPAIGNS_RUN)
    return _transition(request, campaign_id, services.complete_campaign)


@router.post("/{campaign_id}/cancel", response=CampaignRead)
def cancel_campaign(request, campaign_id: UUID):
    request.auth.require(Permission.CAMPAIGNS_EDIT)
    return _transition(request, campaign_id, services.cancel_campaign)


@router.post("/opt-outs", response={201: dict})
def register_opt_out(request, payload: OptOutInput):
    request.auth.require(Permission.SUPPRESSION_MAINTAIN)
    try:
        preference = services.register_opt_out(
            organisation=_organisation(request),
            phone_number=payload.phone_number,
            reason=payload.reason,
            source=payload.source,
            actor=request.auth,
        )
    except KoraError as exc:
        raise HttpError(exc.http_status, exc.message) from exc
    return 201, {
        "phone_number": preference.phone_number,
        "allow_calls": preference.allow_calls,
    }


@router.get("/suppressions", response=list[dict])
def list_suppressions(request, active: bool = True, limit: int = 200):
    request.auth.require(Permission.SUPPRESSION_MAINTAIN)
    qs = SuppressionEntry.objects.filter(
        organisation_id=request.auth.organisation_id, is_active=active
    ).order_by("-created_at")
    return list(qs[: min(limit, 1000)])


@router.post("/suppressions", response={201: dict})
def add_suppression(request, payload: SuppressionInput):
    request.auth.require(Permission.SUPPRESSION_MAINTAIN)
    try:
        entry = services.add_suppression(
            organisation=_organisation(request),
            phone_number=payload.phone_number,
            reason=payload.reason,
            source=payload.source,
            expires_at=payload.expires_at,
            actor=request.auth,
        )
    except KoraError as exc:
        raise HttpError(exc.http_status, exc.message) from exc
    return 201, {"id": str(entry.id), "phone_number": entry.phone_number}


@router.post("/suppressions/lift", response={200: dict})
def lift_suppression(request, payload: SuppressionInput):
    request.auth.require(Permission.SUPPRESSION_MAINTAIN)
    removed = services.lift_suppression(
        organisation=_organisation(request),
        phone_number=payload.phone_number,
        actor=request.auth,
    )
    return {"removed": removed}


@router.get("/callbacks", response=list[CallbackRead])
def list_callbacks(
    request, status: str | None = None, limit: int = 200
):
    request.auth.require(Permission.CALLBACKS_READ)
    qs = CallbackRequest.objects.select_related(
        "interaction", "contact_centre", "queue", "voice_agent"
    ).filter(organisation_id=request.auth.organisation_id)
    if status:
        qs = qs.filter(status=status)
    return qs.order_by("-created_at")[: min(limit, 1000)]


@router.post("/callbacks", response={201: CallbackRead})
def create_callback(request, payload: CallbackCreate):
    request.auth.require(Permission.CALLBACKS_CREATE)
    org_id = request.auth.organisation_id

    interaction = None
    if payload.interaction_id:
        from apps.interactions.models import Interaction

        interaction = get_object_or_404(
            Interaction.objects.filter(organisation_id=org_id),
            id=payload.interaction_id,
        )

    if payload.channel_connection_id or interaction is None:
        channel_connection = get_object_or_404(
            ChannelConnection.objects.select_related("contact_centre").filter(
                organisation_id=org_id,
                status=ChannelConnection.Status.ACTIVE,
            ),
            id=payload.channel_connection_id,
        )
    else:
        channel_connection = interaction.channel_connection

    queue = None
    if payload.queue_id:
        from apps.contact_centres.models import Queue

        queue = get_object_or_404(
            Queue.objects.filter(organisation_id=org_id),
            id=payload.queue_id,
        )

    voice_agent = None
    if payload.voice_agent_id:
        from apps.voice_agents.models import VoiceAgent

        voice_agent = get_object_or_404(
            VoiceAgent.objects.filter(organisation_id=org_id),
            id=payload.voice_agent_id,
        )

    try:
        callback = services.create_callback_request(
            organisation=channel_connection.organisation,
            channel_connection=channel_connection,
            phone_number=(
                payload.phone_number
                or getattr(interaction, "from_number", "") or ""
            ),
            contact_centre=channel_connection.contact_centre,
            queue=queue,
            voice_agent=voice_agent,
            interaction=interaction,
            callback_reason=payload.callback_reason,
            preferred_at=payload.preferred_at,
            expires_at=payload.expires_at,
            requested_by=request.auth,
            actor=request.auth,
        )
    except KoraError as exc:
        raise HttpError(exc.http_status, exc.message) from exc
    return 201, callback


@router.post("/callbacks/{callback_id}/cancel", response=CallbackRead)
def cancel_callback(
    request, callback_id: UUID, payload: CallbackCancel = None
):
    request.auth.require(Permission.CALLBACKS_CREATE)
    callback = _get_callback(request, callback_id)
    try:
        return services.cancel_callback(
            callback=callback,
            reason=(payload.reason if payload else ""),
            actor=request.auth,
        )
    except KoraError as exc:
        raise HttpError(exc.http_status, exc.message) from exc
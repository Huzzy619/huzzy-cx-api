"""HTTP operations for campaigns, suppressions, and callbacks."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from asgiref.sync import sync_to_async
from django.http import Http404

from apps.campaigns.repositories.campaign import (
    callback_request_repository,
    campaign_audience_repository,
    campaign_contact_repository,
    campaign_metric_repository,
    dial_attempt_repository,
    outbound_campaign_repository,
    suppression_entry_repository,
)
from apps.campaigns.services import dialler
from apps.common.base_service import BaseService
from apps.contact_centres.models import ChannelConnection
from apps.contact_centres.repositories.contact_centre import (
    channel_connection_repository,
    contact_centre_repository,
    queue_repository,
)
from apps.interactions.repositories.interaction import interaction_repository
from apps.organisations.repositories.organisation import organisation_repository
from apps.voice_agents.repositories.voice_agent import voice_agent_repository


def _organisation(organisation_id):
    organisation = organisation_repository.filter_first(id=organisation_id)
    if organisation is None:
        raise Http404
    return organisation


def _campaign(organisation_id, campaign_id: UUID):
    campaign = outbound_campaign_repository.in_organisation(
        organisation_id=organisation_id, campaign_id=campaign_id
    )
    if campaign is None:
        raise Http404
    return campaign


def _callback(organisation_id, callback_id: UUID):
    callback = callback_request_repository.in_organisation(
        organisation_id=organisation_id, callback_id=callback_id
    )
    if callback is None:
        raise Http404
    return callback


def _active_centre(organisation_id, centre_id):
    centre = contact_centre_repository.filter_first(
        organisation_id=organisation_id, id=centre_id, is_active=True
    )
    if centre is None:
        raise Http404
    return centre


def _active_channel(organisation_id, channel_id):
    channel = channel_connection_repository.filter(
        organisation_id=organisation_id,
        status=ChannelConnection.Status.ACTIVE,
        id=channel_id,
        related_objects=["contact_centre", "organisation"],
    ).first()
    if channel is None:
        raise Http404
    return channel


def _voice_agent(organisation_id, agent_id):
    agent = voice_agent_repository.filter_first(
        organisation_id=organisation_id, id=agent_id
    )
    if agent is None:
        raise Http404
    return agent


def list_campaigns(*, organisation_id, status: str | None):
    return outbound_campaign_repository.for_organisation(
        organisation_id, status=status
    )


def create_campaign(*, organisation_id, payload, actor):
    centre = _active_centre(organisation_id, payload.contact_centre_id)
    channel = _active_channel(organisation_id, payload.channel_connection_id)
    agent = _voice_agent(organisation_id, payload.voice_agent_id)
    return dialler.create_campaign(
        organisation=centre.organisation,
        contact_centre=centre,
        channel_connection=channel,
        voice_agent=agent,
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
        actor=actor,
    )


def get_campaign(*, organisation_id, campaign_id):
    return _campaign(organisation_id, campaign_id)


def import_audience(*, organisation_id, campaign_id, payload, actor):
    campaign = _campaign(organisation_id, campaign_id)
    contacts = [
        {"phone_number": contact.phone_number, "priority": contact.priority}
        for contact in payload.contacts
    ]
    return dialler.import_campaign_audience(
        campaign=campaign,
        name=payload.name,
        contacts=contacts,
        source_reference=payload.source_reference,
        actor=actor,
    )


def list_audiences(*, organisation_id, campaign_id):
    campaign = _campaign(organisation_id, campaign_id)
    return campaign_audience_repository.for_campaign(campaign)


def list_contacts(*, organisation_id, campaign_id, status, limit):
    campaign = _campaign(organisation_id, campaign_id)
    return campaign_contact_repository.for_campaign(
        campaign, status=status, limit=limit
    )


def list_attempts(*, organisation_id, campaign_id, status, limit):
    campaign = _campaign(organisation_id, campaign_id)
    return dial_attempt_repository.for_campaign(
        campaign, status=status, limit=limit
    )


def campaign_metrics(*, organisation_id, campaign_id):
    campaign = _campaign(organisation_id, campaign_id)
    dialler.refresh_campaign_metrics(campaign)
    return campaign_metric_repository.for_campaign(campaign)


def approve(*, organisation_id, campaign_id, actor):
    return dialler.approve_campaign(
        campaign=_campaign(organisation_id, campaign_id), actor=actor
    )


def schedule(*, organisation_id, campaign_id, payload, actor):
    return dialler.schedule_campaign(
        campaign=_campaign(organisation_id, campaign_id),
        scheduled_start=payload.scheduled_start,
        scheduled_end=payload.scheduled_end,
        actor=actor,
    )


def start(*, organisation_id, campaign_id, actor):
    return dialler.start_campaign(
        campaign=_campaign(organisation_id, campaign_id), actor=actor
    )


def pause(*, organisation_id, campaign_id, reason):
    return dialler.pause_campaign(
        campaign=_campaign(organisation_id, campaign_id), reason=reason
    )


def resume(*, organisation_id, campaign_id):
    return dialler.resume_campaign(campaign=_campaign(organisation_id, campaign_id))


def complete(*, organisation_id, campaign_id, actor):
    return dialler.complete_campaign(
        campaign=_campaign(organisation_id, campaign_id), actor=actor
    )


def cancel(*, organisation_id, campaign_id, actor):
    return dialler.cancel_campaign(
        campaign=_campaign(organisation_id, campaign_id), actor=actor
    )


def opt_out(*, organisation_id, payload, actor):
    return dialler.register_opt_out(
        organisation=_organisation(organisation_id),
        phone_number=payload.phone_number,
        reason=payload.reason,
        source=payload.source,
        actor=actor,
    )


def list_suppressions(*, organisation_id, active, limit):
    return suppression_entry_repository.for_organisation(
        organisation_id, active=active, limit=limit
    )


def add_suppression(*, organisation_id, payload, actor):
    return dialler.add_suppression(
        organisation=_organisation(organisation_id),
        phone_number=payload.phone_number,
        reason=payload.reason,
        source=payload.source,
        expires_at=payload.expires_at,
        actor=actor,
    )


def lift_suppression(*, organisation_id, payload, actor):
    return dialler.lift_suppression(
        organisation=_organisation(organisation_id),
        phone_number=payload.phone_number,
        actor=actor,
    )


def list_callbacks(*, organisation_id, status, limit):
    return callback_request_repository.for_organisation(
        organisation_id, status=status, limit=limit
    )


def create_callback(*, organisation_id, payload, actor):
    interaction = None
    if payload.interaction_id:
        interaction = interaction_repository.in_organisation(
            organisation_id=organisation_id, interaction_id=payload.interaction_id
        )
        if interaction is None:
            raise Http404

    if payload.channel_connection_id or interaction is None:
        channel = _active_channel(organisation_id, payload.channel_connection_id)
    else:
        channel = interaction.channel_connection

    queue = None
    if payload.queue_id:
        queue = queue_repository.filter_first(
            organisation_id=organisation_id, id=payload.queue_id
        )
        if queue is None:
            raise Http404

    agent = None
    if payload.voice_agent_id:
        agent = _voice_agent(organisation_id, payload.voice_agent_id)

    return dialler.create_callback_request(
        organisation=channel.organisation,
        channel_connection=channel,
        phone_number=(
            payload.phone_number or getattr(interaction, "from_number", "") or ""
        ),
        contact_centre=channel.contact_centre,
        queue=queue,
        voice_agent=agent,
        interaction=interaction,
        callback_reason=payload.callback_reason,
        preferred_at=payload.preferred_at,
        expires_at=payload.expires_at,
        requested_by=actor,
        actor=actor,
    )


def cancel_callback(*, organisation_id, callback_id, reason, actor):
    return dialler.cancel_callback(
        callback=_callback(organisation_id, callback_id),
        reason=reason,
        actor=actor,
    )


class _Call(BaseService):
    def __init__(self, fn, /, **fields: Any):
        self.fn = fn
        self.fields = fields

    async def process(self, *args: Any, **kwargs: Any):
        return await sync_to_async(self.fn)(**self.fields)


class ListCampaignsService(_Call):
    def __init__(self, **fields: Any):
        super().__init__(list_campaigns, **fields)


class CreateCampaignService(_Call):
    def __init__(self, **fields: Any):
        super().__init__(create_campaign, **fields)


class GetCampaignService(_Call):
    def __init__(self, **fields: Any):
        super().__init__(get_campaign, **fields)


class ImportAudienceService(_Call):
    def __init__(self, **fields: Any):
        super().__init__(import_audience, **fields)


class ListAudiencesService(_Call):
    def __init__(self, **fields: Any):
        super().__init__(list_audiences, **fields)


class ListContactsService(_Call):
    def __init__(self, **fields: Any):
        super().__init__(list_contacts, **fields)


class ListAttemptsService(_Call):
    def __init__(self, **fields: Any):
        super().__init__(list_attempts, **fields)


class CampaignMetricsService(_Call):
    def __init__(self, **fields: Any):
        super().__init__(campaign_metrics, **fields)


class ApproveCampaignService(_Call):
    def __init__(self, **fields: Any):
        super().__init__(approve, **fields)


class ScheduleCampaignService(_Call):
    def __init__(self, **fields: Any):
        super().__init__(schedule, **fields)


class StartCampaignService(_Call):
    def __init__(self, **fields: Any):
        super().__init__(start, **fields)


class PauseCampaignService(_Call):
    def __init__(self, **fields: Any):
        super().__init__(pause, **fields)


class ResumeCampaignService(_Call):
    def __init__(self, **fields: Any):
        super().__init__(resume, **fields)


class CompleteCampaignService(_Call):
    def __init__(self, **fields: Any):
        super().__init__(complete, **fields)


class CancelCampaignService(_Call):
    def __init__(self, **fields: Any):
        super().__init__(cancel, **fields)


class RegisterOptOutService(_Call):
    def __init__(self, **fields: Any):
        super().__init__(opt_out, **fields)


class ListSuppressionsService(_Call):
    def __init__(self, **fields: Any):
        super().__init__(list_suppressions, **fields)


class AddSuppressionService(_Call):
    def __init__(self, **fields: Any):
        super().__init__(add_suppression, **fields)


class LiftSuppressionService(_Call):
    def __init__(self, **fields: Any):
        super().__init__(lift_suppression, **fields)


class ListCallbacksService(_Call):
    def __init__(self, **fields: Any):
        super().__init__(list_callbacks, **fields)


class CreateCallbackService(_Call):
    def __init__(self, **fields: Any):
        super().__init__(create_callback, **fields)


class CancelCallbackService(_Call):
    def __init__(self, **fields: Any):
        super().__init__(cancel_callback, **fields)

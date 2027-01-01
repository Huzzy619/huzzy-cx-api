"""HTTP operations for campaigns, suppressions, and callbacks."""

from typing import Any
from uuid import UUID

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
from apps.campaigns.services.dialling import facade as dialler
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


class GetOrganisationService(BaseService):
    def __init__(self, *, organisation_id):
        self.organisation_id = organisation_id

    async def process(self, *args: Any, **kwargs: Any):
        organisation = await organisation_repository.afilter_first(
            id=self.organisation_id
        )
        if organisation is None:
            raise Http404

        return organisation


class GetCampaignService(BaseService):
    def __init__(self, *, organisation_id, campaign_id: UUID):
        self.organisation_id = organisation_id
        self.campaign_id = campaign_id

    async def process(self, *args: Any, **kwargs: Any):
        campaign = await outbound_campaign_repository.in_organisation(
            organisation_id=self.organisation_id,
            campaign_id=self.campaign_id,
        )
        if campaign is None:
            raise Http404

        return campaign


class GetActiveChannelService(BaseService):
    def __init__(self, *, organisation_id, channel_id):
        self.organisation_id = organisation_id
        self.channel_id = channel_id

    async def process(self, *args: Any, **kwargs: Any):
        channel = await channel_connection_repository.afilter_first(
            organisation_id=self.organisation_id,
            status=ChannelConnection.Status.ACTIVE,
            id=self.channel_id,
            related_objects=["contact_centre", "organisation"],
        )
        if channel is None:
            raise Http404

        return channel


class GetVoiceAgentService(BaseService):
    def __init__(self, *, organisation_id, agent_id):
        self.organisation_id = organisation_id
        self.agent_id = agent_id

    async def process(self, *args: Any, **kwargs: Any):
        agent = await voice_agent_repository.afilter_first(
            organisation_id=self.organisation_id,
            id=self.agent_id,
            related_objects=["active_version", "contact_centre"],
        )
        if agent is None:
            raise Http404

        return agent


class ListCampaignsService(BaseService):
    def __init__(self, *, organisation_id, status):
        self.organisation_id = organisation_id
        self.status = status

    async def process(self, *args: Any, **kwargs: Any):
        return await outbound_campaign_repository.for_organisation(
            self.organisation_id, status=self.status
        )


class CreateCampaignService(BaseService):
    def __init__(self, *, organisation_id, payload, actor):
        self.organisation_id = organisation_id
        self.payload = payload
        self.actor = actor

    async def process(self, *args: Any, **kwargs: Any):
        payload = self.payload
        centre = await contact_centre_repository.afilter_first(
            organisation_id=self.organisation_id,
            id=payload.contact_centre_id,
            is_active=True,
            related_objects=["organisation"],
        )
        if centre is None:
            raise Http404

        channel = await GetActiveChannelService(
            organisation_id=self.organisation_id,
            channel_id=payload.channel_connection_id,
        ).process()
        agent = await GetVoiceAgentService(
            organisation_id=self.organisation_id,
            agent_id=payload.voice_agent_id,
        ).process()
        workflow = None
        workflow_id = getattr(payload, "workflow_definition_id", None)
        if workflow_id:
            from apps.workflows.models import WorkflowDefinition

            workflow = await WorkflowDefinition.objects.filter(
                pk=workflow_id,
                organisation_id=self.organisation_id,
                active_version_id__isnull=False,
            ).afirst()
            if workflow is None:
                from apps.common.exceptions import ValidationError

                raise ValidationError(
                    "Publish the workflow before binding it to a campaign."
                )

        return await dialler.create_campaign(
            organisation=centre.organisation,
            contact_centre=centre,
            channel_connection=channel,
            voice_agent=agent,
            name=payload.name,
            description=payload.description,
            purpose=payload.purpose,
            scheduled_start=payload.scheduled_start,
            scheduled_end=payload.scheduled_end,
            contact_hours_start=payload.contact_hours_start,
            contact_hours_end=payload.contact_hours_end,
            max_calls_per_minute=payload.max_calls_per_minute,
            max_concurrent_calls=payload.max_concurrent_calls,
            attempt_cap=payload.attempt_cap,
            retry_after_seconds=payload.retry_after_seconds,
            estimated_minutes_per_attempt=payload.estimated_minutes_per_attempt,
            workflow_definition=workflow,
            actor=self.actor,
        )


class ImportAudienceService(BaseService):
    def __init__(self, *, organisation_id, campaign_id: UUID, payload, actor):
        self.organisation_id = organisation_id
        self.campaign_id = campaign_id
        self.payload = payload
        self.actor = actor

    async def process(self, *args: Any, **kwargs: Any):
        contacts = [
            {
                "phone_number": contact.phone_number,
                "priority": contact.priority,
                "consent_ref": contact.consent_ref,
                "consent_at": contact.consent_at,
                "consent_purpose": contact.consent_purpose,
                "time_zone": contact.time_zone,
            }
            for contact in self.payload.contacts
        ]
        return await dialler.import_campaign_audience(
            organisation_id=self.organisation_id,
            campaign_id=self.campaign_id,
            name=self.payload.name,
            contacts=contacts,
            source_reference=self.payload.source_reference,
            consent_attested=self.payload.consent_attested,
            actor=self.actor,
        )


class ListAudiencesService(BaseService):
    def __init__(self, *, organisation_id, campaign_id):
        self.organisation_id = organisation_id
        self.campaign_id = campaign_id

    async def process(self, *args: Any, **kwargs: Any):
        campaign = await GetCampaignService(
            organisation_id=self.organisation_id, campaign_id=self.campaign_id
        ).process()
        return await campaign_audience_repository.for_campaign(campaign)


class CampaignPreviewService(BaseService):
    def __init__(self, *, organisation_id, campaign_id):
        self.organisation_id = organisation_id
        self.campaign_id = campaign_id

    async def process(self, *args: Any, **kwargs: Any):
        campaign = await GetCampaignService(
            organisation_id=self.organisation_id, campaign_id=self.campaign_id
        ).process()
        return await dialler.preview_campaign(campaign=campaign)


class ListContactsService(BaseService):
    def __init__(self, *, organisation_id, campaign_id, status, limit):
        self.organisation_id = organisation_id
        self.campaign_id = campaign_id
        self.status = status
        self.limit = limit

    async def process(self, *args: Any, **kwargs: Any):
        campaign = await GetCampaignService(
            organisation_id=self.organisation_id, campaign_id=self.campaign_id
        ).process()
        return await campaign_contact_repository.for_campaign(
            campaign, status=self.status, limit=self.limit
        )


class ListAttemptsService(BaseService):
    def __init__(self, *, organisation_id, campaign_id, status, limit):
        self.organisation_id = organisation_id
        self.campaign_id = campaign_id
        self.status = status
        self.limit = limit

    async def process(self, *args: Any, **kwargs: Any):
        campaign = await GetCampaignService(
            organisation_id=self.organisation_id, campaign_id=self.campaign_id
        ).process()
        return await dial_attempt_repository.for_campaign(
            campaign, status=self.status, limit=self.limit
        )


class CampaignMetricsService(BaseService):
    def __init__(self, *, organisation_id, campaign_id):
        self.organisation_id = organisation_id
        self.campaign_id = campaign_id

    async def process(self, *args: Any, **kwargs: Any):
        campaign = await GetCampaignService(
            organisation_id=self.organisation_id, campaign_id=self.campaign_id
        ).process()
        await dialler.campaign_metric(campaign)
        return await campaign_metric_repository.for_campaign(campaign)


class ApproveCampaignService(BaseService):
    def __init__(self, *, organisation_id, campaign_id, actor):
        self.organisation_id = organisation_id
        self.campaign_id = campaign_id
        self.actor = actor

    async def process(self, *args: Any, **kwargs: Any):
        campaign = await GetCampaignService(
            organisation_id=self.organisation_id, campaign_id=self.campaign_id
        ).process()
        return await dialler.approve_campaign(campaign=campaign, actor=self.actor)


class ScheduleCampaignService(BaseService):
    def __init__(self, *, organisation_id, campaign_id, payload, actor):
        self.organisation_id = organisation_id
        self.campaign_id = campaign_id
        self.payload = payload
        self.actor = actor

    async def process(self, *args: Any, **kwargs: Any):
        campaign = await GetCampaignService(
            organisation_id=self.organisation_id, campaign_id=self.campaign_id
        ).process()
        return await dialler.schedule_campaign(
            campaign=campaign,
            scheduled_start=self.payload.scheduled_start,
            scheduled_end=self.payload.scheduled_end,
            actor=self.actor,
        )


class StartCampaignService(BaseService):
    def __init__(self, *, organisation_id, campaign_id, actor):
        self.organisation_id = organisation_id
        self.campaign_id = campaign_id
        self.actor = actor

    async def process(self, *args: Any, **kwargs: Any):
        campaign = await GetCampaignService(
            organisation_id=self.organisation_id, campaign_id=self.campaign_id
        ).process()
        return await dialler.start_campaign(campaign=campaign, actor=self.actor)


class PauseCampaignService(BaseService):
    def __init__(self, *, organisation_id, campaign_id, reason):
        self.organisation_id = organisation_id
        self.campaign_id = campaign_id
        self.reason = reason

    async def process(self, *args: Any, **kwargs: Any):
        campaign = await GetCampaignService(
            organisation_id=self.organisation_id, campaign_id=self.campaign_id
        ).process()
        return await dialler.pause_campaign(campaign=campaign, reason=self.reason)


class ResumeCampaignService(BaseService):
    def __init__(self, *, organisation_id, campaign_id):
        self.organisation_id = organisation_id
        self.campaign_id = campaign_id

    async def process(self, *args: Any, **kwargs: Any):
        campaign = await GetCampaignService(
            organisation_id=self.organisation_id, campaign_id=self.campaign_id
        ).process()
        return await dialler.resume_campaign(campaign=campaign)


class CompleteCampaignService(BaseService):
    def __init__(self, *, organisation_id, campaign_id, actor):
        self.organisation_id = organisation_id
        self.campaign_id = campaign_id
        self.actor = actor

    async def process(self, *args: Any, **kwargs: Any):
        campaign = await GetCampaignService(
            organisation_id=self.organisation_id, campaign_id=self.campaign_id
        ).process()
        return await dialler.complete_campaign(campaign=campaign, actor=self.actor)


class CancelCampaignService(BaseService):
    def __init__(self, *, organisation_id, campaign_id, actor):
        self.organisation_id = organisation_id
        self.campaign_id = campaign_id
        self.actor = actor

    async def process(self, *args: Any, **kwargs: Any):
        campaign = await GetCampaignService(
            organisation_id=self.organisation_id, campaign_id=self.campaign_id
        ).process()
        return await dialler.cancel_campaign(campaign=campaign, actor=self.actor)


class RegisterOptOutService(BaseService):
    def __init__(self, *, organisation_id, payload, actor):
        self.organisation_id = organisation_id
        self.payload = payload
        self.actor = actor

    async def process(self, *args: Any, **kwargs: Any):
        organisation = await GetOrganisationService(
            organisation_id=self.organisation_id
        ).process()
        return await dialler.register_opt_out(
            organisation=organisation,
            phone_number=self.payload.phone_number,
            reason=self.payload.reason,
            source=self.payload.source,
            actor=self.actor,
        )


class ListSuppressionsService(BaseService):
    def __init__(self, *, organisation_id, active, limit):
        self.organisation_id = organisation_id
        self.active = active
        self.limit = limit

    async def process(self, *args: Any, **kwargs: Any):
        return await suppression_entry_repository.for_organisation(
            self.organisation_id, active=self.active, limit=self.limit
        )


class AddSuppressionService(BaseService):
    def __init__(self, *, organisation_id, payload, actor):
        self.organisation_id = organisation_id
        self.payload = payload
        self.actor = actor

    async def process(self, *args: Any, **kwargs: Any):
        organisation = await GetOrganisationService(
            organisation_id=self.organisation_id
        ).process()
        return await dialler.add_suppression(
            organisation=organisation,
            phone_number=self.payload.phone_number,
            reason=self.payload.reason,
            source=self.payload.source,
            expires_at=self.payload.expires_at,
            actor=self.actor,
        )


class LiftSuppressionService(BaseService):
    def __init__(self, *, organisation_id, payload, actor):
        self.organisation_id = organisation_id
        self.payload = payload
        self.actor = actor

    async def process(self, *args: Any, **kwargs: Any):
        organisation = await GetOrganisationService(
            organisation_id=self.organisation_id
        ).process()
        return await dialler.lift_suppression(
            organisation=organisation,
            phone_number=self.payload.phone_number,
            actor=self.actor,
        )


class ListCallbacksService(BaseService):
    def __init__(self, *, organisation_id, status, limit):
        self.organisation_id = organisation_id
        self.status = status
        self.limit = limit

    async def process(self, *args: Any, **kwargs: Any):
        return await callback_request_repository.for_organisation(
            self.organisation_id, status=self.status, limit=self.limit
        )


async def _requesting_user(actor):
    """The User who asked for the callback. Views pass the caller's security
    context, which holds only the user's id."""

    from apps.identity.models import User

    if actor is None or isinstance(actor, User):
        return actor

    user_id = getattr(actor, "user_id", None)
    return await User.objects.filter(pk=user_id).afirst() if user_id else None


class CreateCallbackService(BaseService):
    def __init__(self, *, organisation_id, payload, actor):
        self.organisation_id = organisation_id
        self.payload = payload
        self.actor = actor

    async def process(self, *args: Any, **kwargs: Any):
        """Find the channel, queue and agent for a callback, then record it.

        With no channel given, the one from the original conversation is used.
        """

        payload = self.payload
        interaction = None

        if payload.interaction_id:
            interaction = await interaction_repository.afilter_first(
                organisation_id=self.organisation_id,
                id=payload.interaction_id,
                related_objects=[
                    "channel_connection__organisation",
                    "channel_connection__contact_centre",
                ],
            )
            if interaction is None:
                raise Http404

        if payload.channel_connection_id or interaction is None:
            channel = await GetActiveChannelService(
                organisation_id=self.organisation_id,
                channel_id=payload.channel_connection_id,
            ).process()
        else:
            channel = interaction.channel_connection

        if channel is None:
            raise Http404

        queue = None

        if payload.queue_id:
            queue = await queue_repository.afilter_first(
                organisation_id=self.organisation_id, id=payload.queue_id
            )
            if queue is None:
                raise Http404

        agent = None

        if payload.voice_agent_id:
            agent = await GetVoiceAgentService(
                organisation_id=self.organisation_id,
                agent_id=payload.voice_agent_id,
            ).process()

        return await dialler.create_callback_request(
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
            variables=payload.variables,
            requested_by=await _requesting_user(self.actor),
            actor=self.actor,
        )


class CancelCallbackService(BaseService):
    def __init__(self, *, organisation_id, callback_id: UUID, reason, actor):
        self.organisation_id = organisation_id
        self.callback_id = callback_id
        self.reason = reason
        self.actor = actor

    async def process(self, *args: Any, **kwargs: Any):
        callback = await callback_request_repository.in_organisation(
            organisation_id=self.organisation_id,
            callback_id=self.callback_id,
        )
        if callback is None:
            raise Http404

        return await dialler.cancel_callback(
            callback=callback, reason=self.reason, actor=self.actor
        )

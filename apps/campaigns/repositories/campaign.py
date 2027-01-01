"""Database access for campaigns, their audiences, contacts and dial attempts."""

from apps.campaigns.models import (
    CallbackRequest,
    CampaignAudience,
    CampaignContact,
    CampaignMetric,
    ContactPreference,
    DialAttempt,
    OutboundCampaign,
    SuppressionEntry,
)
from apps.common.base_repository import BaseRepository


class OutboundCampaignRepository(BaseRepository[OutboundCampaign]):
    model = OutboundCampaign

    async def for_organisation(self, organisation_id, *, status: str | None = None):
        qs = self.filter(organisation_id=organisation_id).order_by("-created_at")

        if status:
            qs = qs.filter(status=status)

        return [campaign async for campaign in qs]

    async def in_organisation(self, *, organisation_id, campaign_id):
        return await self.afilter_first(
            organisation_id=organisation_id,
            id=campaign_id,
            related_objects=[
                "organisation",
                "contact_centre",
                "channel_connection",
                "voice_agent",
            ],
        )


class CampaignAudienceRepository(BaseRepository[CampaignAudience]):
    model = CampaignAudience

    async def for_campaign(self, campaign) -> list[CampaignAudience]:
        qs = self.filter(campaign=campaign).order_by("-created_at")
        return [audience async for audience in qs]


class CampaignContactRepository(BaseRepository[CampaignContact]):
    model = CampaignContact

    async def for_campaign(
        self, campaign, *, status: str | None = None, limit: int = 200
    ):
        qs = self.filter(campaign=campaign).order_by("priority", "created_at")

        if status:
            qs = qs.filter(status=status)

        return [contact async for contact in qs[: min(limit, 1000)]]


class DialAttemptRepository(BaseRepository[DialAttempt]):
    model = DialAttempt

    async def for_campaign(
        self, campaign, *, status: str | None = None, limit: int = 200
    ):
        qs = self.filter(campaign=campaign).order_by("-created_at")

        if status:
            qs = qs.filter(status=status)

        return [attempt async for attempt in qs[: min(limit, 1000)]]


class CallbackRequestRepository(BaseRepository[CallbackRequest]):
    model = CallbackRequest

    async def for_organisation(
        self, organisation_id, *, status: str | None = None, limit: int = 200
    ):
        qs = self.filter(
            organisation_id=organisation_id,
            related_objects=["interaction", "contact_centre", "queue", "voice_agent"],
        )

        if status:
            qs = qs.filter(status=status)

        qs = qs.order_by("-created_at")[: min(limit, 1000)]
        return [callback async for callback in qs]

    async def in_organisation(self, *, organisation_id, callback_id):
        return await self.afilter_first(
            organisation_id=organisation_id,
            id=callback_id,
            related_objects=["organisation"],
        )


class CampaignMetricRepository(BaseRepository[CampaignMetric]):
    model = CampaignMetric

    async def for_campaign(self, campaign) -> list[CampaignMetric]:
        qs = self.filter(campaign=campaign).order_by("-period_start")
        return [metric async for metric in qs]


class ContactPreferenceRepository(BaseRepository[ContactPreference]):
    model = ContactPreference


class SuppressionEntryRepository(BaseRepository[SuppressionEntry]):
    model = SuppressionEntry

    async def for_organisation(
        self, organisation_id, *, active: bool = True, limit: int = 200
    ):
        qs = self.filter(organisation_id=organisation_id, is_active=active).order_by(
            "-created_at"
        )
        return [entry async for entry in qs[: min(limit, 1000)]]


outbound_campaign_repository = OutboundCampaignRepository()
campaign_audience_repository = CampaignAudienceRepository()
campaign_contact_repository = CampaignContactRepository()
dial_attempt_repository = DialAttemptRepository()
callback_request_repository = CallbackRequestRepository()
campaign_metric_repository = CampaignMetricRepository()
contact_preference_repository = ContactPreferenceRepository()
suppression_entry_repository = SuppressionEntryRepository()

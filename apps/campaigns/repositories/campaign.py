from __future__ import annotations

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

    def for_organisation(self, organisation_id, *, status: str | None = None):
        qs = self.filter(organisation_id=organisation_id).order_by("-created_at")
        if status:
            qs = qs.filter(status=status)
        return list(qs)

    def in_organisation(self, *, organisation_id, campaign_id):
        return self.filter(
            organisation_id=organisation_id,
            id=campaign_id,
            related_objects=["contact_centre", "channel_connection", "voice_agent"],
        ).first()


class CampaignAudienceRepository(BaseRepository[CampaignAudience]):
    model = CampaignAudience

    def for_campaign(self, campaign) -> list[CampaignAudience]:
        return list(self.filter(campaign=campaign).order_by("-created_at"))


class CampaignContactRepository(BaseRepository[CampaignContact]):
    model = CampaignContact

    def for_campaign(self, campaign, *, status: str | None = None, limit: int = 200):
        qs = self.filter(campaign=campaign).order_by("priority", "created_at")
        if status:
            qs = qs.filter(status=status)
        return list(qs[: min(limit, 1000)])


class DialAttemptRepository(BaseRepository[DialAttempt]):
    model = DialAttempt

    def for_campaign(self, campaign, *, status: str | None = None, limit: int = 200):
        qs = self.filter(campaign=campaign).order_by("-created_at")
        if status:
            qs = qs.filter(status=status)
        return list(qs[: min(limit, 1000)])


class CallbackRequestRepository(BaseRepository[CallbackRequest]):
    model = CallbackRequest

    def for_organisation(
        self, organisation_id, *, status: str | None = None, limit: int = 200
    ):
        qs = self.filter(
            organisation_id=organisation_id,
            related_objects=["interaction", "contact_centre", "queue", "voice_agent"],
        )
        if status:
            qs = qs.filter(status=status)
        return list(qs.order_by("-created_at")[: min(limit, 1000)])

    def in_organisation(self, *, organisation_id, callback_id):
        return self.filter_first(organisation_id=organisation_id, id=callback_id)


class CampaignMetricRepository(BaseRepository[CampaignMetric]):
    model = CampaignMetric

    def for_campaign(self, campaign) -> list[CampaignMetric]:
        return list(self.filter(campaign=campaign).order_by("-period_start"))


class ContactPreferenceRepository(BaseRepository[ContactPreference]):
    model = ContactPreference


class SuppressionEntryRepository(BaseRepository[SuppressionEntry]):
    model = SuppressionEntry

    def for_organisation(
        self, organisation_id, *, active: bool = True, limit: int = 200
    ):
        qs = self.filter(organisation_id=organisation_id, is_active=active).order_by(
            "-created_at"
        )
        return list(qs[: min(limit, 1000)])


outbound_campaign_repository = OutboundCampaignRepository()
campaign_audience_repository = CampaignAudienceRepository()
campaign_contact_repository = CampaignContactRepository()
dial_attempt_repository = DialAttemptRepository()
callback_request_repository = CallbackRequestRepository()
campaign_metric_repository = CampaignMetricRepository()
contact_preference_repository = ContactPreferenceRepository()
suppression_entry_repository = SuppressionEntryRepository()

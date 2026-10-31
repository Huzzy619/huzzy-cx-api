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


class CampaignAudienceRepository(BaseRepository[CampaignAudience]):
    model = CampaignAudience


class CampaignContactRepository(BaseRepository[CampaignContact]):
    model = CampaignContact


class DialAttemptRepository(BaseRepository[DialAttempt]):
    model = DialAttempt


class CallbackRequestRepository(BaseRepository[CallbackRequest]):
    model = CallbackRequest


class CampaignMetricRepository(BaseRepository[CampaignMetric]):
    model = CampaignMetric


class ContactPreferenceRepository(BaseRepository[ContactPreference]):
    model = ContactPreference


class SuppressionEntryRepository(BaseRepository[SuppressionEntry]):
    model = SuppressionEntry


outbound_campaign_repository = OutboundCampaignRepository()
campaign_audience_repository = CampaignAudienceRepository()
campaign_contact_repository = CampaignContactRepository()
dial_attempt_repository = DialAttemptRepository()
callback_request_repository = CallbackRequestRepository()
campaign_metric_repository = CampaignMetricRepository()
contact_preference_repository = ContactPreferenceRepository()
suppression_entry_repository = SuppressionEntryRepository()

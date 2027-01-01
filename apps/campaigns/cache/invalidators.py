"""Clears cached campaign figures when contacts or dial attempts change."""

from apps.campaigns.cache import campaigns_changed
from apps.campaigns.models import (
    CampaignAudience,
    CampaignContact,
    DialAttempt,
    OutboundCampaign,
)
from apps.common.cache_layer import invalidates_on


@invalidates_on(OutboundCampaign, CampaignAudience, CampaignContact, DialAttempt)
def campaign_progress_changed(row, *, deleted):
    campaigns_changed(row.organisation_id)

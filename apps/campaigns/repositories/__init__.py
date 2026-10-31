from apps.campaigns.repositories.campaign import (
    callback_request_repository,
    campaign_audience_repository,
    campaign_contact_repository,
    campaign_metric_repository,
    contact_preference_repository,
    dial_attempt_repository,
    outbound_campaign_repository,
    suppression_entry_repository,
)

__all__ = [
    "outbound_campaign_repository",
    "campaign_audience_repository",
    "campaign_contact_repository",
    "dial_attempt_repository",
    "callback_request_repository",
    "campaign_metric_repository",
    "contact_preference_repository",
    "suppression_entry_repository",
]

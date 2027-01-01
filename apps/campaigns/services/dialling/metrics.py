"""Campaign metric counters and rollups."""

import logging

from django.utils import timezone

from apps.campaigns.models import (
    CampaignMetric,
    DialAttempt,
    OutboundCampaign,
)
from apps.campaigns.state import S
from apps.common.db import atomic_core

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Metrics
# ---------------------------------------------------------------------------


def refresh_campaign_metrics(campaign: OutboundCampaign) -> CampaignMetric:
    today = timezone.localdate()
    metric, _ = CampaignMetric.objects.get_or_create(
        campaign=campaign,
        period_start=today,
        defaults={"organisation": campaign.organisation},
    )

    attempts = DialAttempt.objects.filter(campaign=campaign)
    metric.dialed_count = attempts.count()
    metric.connected_count = attempts.filter(
        status__in=[S.CONNECTED, S.COMPLETED]
    ).count()
    metric.completed_count = attempts.filter(status=S.COMPLETED).count()
    metric.abandoned_count = attempts.filter(status=S.ABANDONED).count()
    metric.failed_count = attempts.filter(status=S.FAILED).count()
    metric.unknown_count = attempts.filter(status=S.UNKNOWN).count()
    metric.opted_out_count = campaign.contacts.filter(
        finished_reason="opted_out"
    ).count()
    metric.period_end = today
    metric.save()

    return metric


@atomic_core
def campaign_metric(campaign: OutboundCampaign) -> CampaignMetric:
    return refresh_campaign_metrics(campaign)

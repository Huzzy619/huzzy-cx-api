"""Live campaign progress (RT frame `campaign.updated`, STUDIO-64)."""

import logging

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from apps.campaigns.models import CampaignContact, DialAttempt

logger = logging.getLogger(__name__)


def _publish(organisation_id, campaign_id) -> None:
    if not campaign_id:
        return
    layer = get_channel_layer()
    if layer is None:
        return
    message = {
        "type": "workspace.frame",
        "frame": "campaign.updated",
        "payload": {"campaign_id": str(campaign_id)},
    }
    try:
        async_to_sync(layer.group_send)(f"org.{organisation_id}.workspace", message)
    except Exception:  # noqa: BLE001 - live updates are best effort
        logger.exception("Failed to publish campaign.updated")


@receiver(post_save, sender=DialAttempt, dispatch_uid="campaigns.attempt_updated")
def attempt_updated(sender, instance: DialAttempt, **kwargs) -> None:
    _publish(instance.organisation_id, instance.campaign_id)


@receiver(post_save, sender=CampaignContact, dispatch_uid="campaigns.contact_updated")
def contact_updated(sender, instance: CampaignContact, **kwargs) -> None:
    _publish(instance.organisation_id, instance.campaign_id)


@receiver(post_delete, sender=CampaignContact, dispatch_uid="campaigns.contact_removed")
def contact_removed(sender, instance: CampaignContact, **kwargs) -> None:
    _publish(instance.organisation_id, instance.campaign_id)

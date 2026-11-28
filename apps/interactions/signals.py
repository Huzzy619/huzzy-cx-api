"""Live updates for conversations (RT frame `interaction.updated`)."""

import logging

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.db.models.signals import post_save
from django.dispatch import receiver

from apps.interactions.models import Interaction

logger = logging.getLogger(__name__)


@receiver(post_save, sender=Interaction, dispatch_uid="interactions.publish_updated")
def publish_interaction_updated(sender, instance: Interaction, **kwargs) -> None:
    """Tell open consoles in the organisation that this conversation changed.

    The frame carries ids and status only (RT-03); clients refetch the record.
    A failure to publish never blocks the save.
    """
    layer = get_channel_layer()
    if layer is None:
        return
    message = {
        "type": "workspace.frame",
        "frame": "interaction.updated",
        "payload": {"interaction_id": str(instance.pk), "status": instance.status},
    }
    try:
        async_to_sync(layer.group_send)(
            f"org.{instance.organisation_id}.workspace", message
        )
    except Exception:  # noqa: BLE001 - live updates are best effort
        logger.exception("Failed to publish interaction.updated for %s", instance.pk)

"""Live updates for conversations (RT frame `interaction.updated`)."""

import logging

from django.db.models.signals import post_save
from django.dispatch import receiver

from apps.common.ws.publish import publish
from apps.interactions.models import Interaction, InteractionAssignment
from apps.routing.floor_live import floor_changed

logger = logging.getLogger(__name__)


@receiver(post_save, sender=Interaction, dispatch_uid="interactions.publish_updated")
def publish_interaction_updated(sender, instance: Interaction, **kwargs) -> None:
    """Tell open consoles in the organisation that this conversation changed.

    The frame carries ids and status only (RT-03); clients refetch the record.
    A failure to publish never blocks the save.
    """

    publish(
        f"org.{instance.organisation_id}.workspace",
        "interaction.updated",
        {"interaction_id": str(instance.pk), "status": instance.status},
    )
    floor_changed(instance.organisation_id)


@receiver(
    post_save, sender=InteractionAssignment, dispatch_uid="interactions.floor_offer"
)
def offer_changed_floor(sender, instance: InteractionAssignment, **kwargs) -> None:
    """Offers decide the queue numbers on the supervisor floor (M09)."""

    if instance.queue_id is None:
        return

    from apps.contact_centres.models import Queue

    organisation_id = (
        Queue.objects.filter(pk=instance.queue_id)
        .values_list("organisation_id", flat=True)
        .first()
    )
    if organisation_id:
        floor_changed(organisation_id)

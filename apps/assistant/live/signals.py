"""Chat messages are live lines too (ASK-CI-40): a new message on a
conversation in progress goes to its watchers once it is committed."""

from django.db import transaction
from django.db.models.signals import post_save


def message_saved(sender, instance, created: bool, **kwargs) -> None:
    if not created or not instance.body or not instance.interaction_id:
        return

    from apps.assistant.live.lines import keep_and_send
    from apps.interactions.models import Interaction

    def send() -> None:
        started_at = (
            Interaction.objects.filter(id=instance.interaction_id)
            .values_list("started_at", flat=True)
            .first()
        )

        at = None

        if started_at and instance.created_at:
            at = max((instance.created_at - started_at).total_seconds(), 0.0)

        keep_and_send(
            interaction_id=instance.interaction_id,
            role=instance.direction,
            text=instance.body,
            at=at,
        )

    transaction.on_commit(send)


def connect() -> None:
    from apps.messaging.models import Message

    post_save.connect(message_saved, sender=Message, dispatch_uid="assistant.live_line")

"""The first real conversation ends sample mode and records the funnel (ACT-32)."""

import logging

from django.db.models.signals import post_save
from django.dispatch import receiver
from django.utils import timezone

from apps.activation.sample import is_sample_row
from apps.interactions.models import Interaction

logger = logging.getLogger(__name__)


@receiver(
    post_save, sender=Interaction, dispatch_uid="activation.first_real_conversation"
)
def on_interaction_created(
    sender, instance: Interaction, created: bool, **kwargs
) -> None:
    if not created or instance.is_simulation or is_sample_row(instance):
        return

    from apps.activation.models import OnboardingProfile

    now = timezone.now()

    try:
        profile, _ = OnboardingProfile.objects.get_or_create(
            organisation_id=instance.organisation_id
        )
        fields = []

        if profile.first_real_conversation_at is None:
            profile.first_real_conversation_at = now
            fields.append("first_real_conversation_at")

            logger.info(
                "activation.funnel first_real org=%s seconds_since_signup=%s",
                instance.organisation_id,
                int((now - instance.organisation.created_at).total_seconds()),
            )

        if profile.sample_mode:
            profile.sample_mode = False
            profile.sample_auto_off_at = now
            fields += ["sample_mode", "sample_auto_off_at"]

        if fields:
            profile.save(update_fields=[*fields, "updated_at"])
    except Exception:  # noqa: BLE001 - activation bookkeeping never blocks a conversation
        logger.exception("activation signal failed for %s", instance.pk)

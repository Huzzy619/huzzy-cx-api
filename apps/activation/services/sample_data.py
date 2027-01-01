# ruff: noqa: E501  (template and sample copy reads better unwrapped)
"""Sample mode (ACT-30–32): clearly labelled simulated conversations, removable in one click.

Rows carry ``metadata.is_sample`` and ``is_simulation=False`` (sample is a distinct flag).
They create no voice usage, so billing never sees them; metrics, exports and the
activation signal exclude them.
"""

import logging
from datetime import timedelta

from asgiref.sync import sync_to_async
from django.db import transaction
from django.utils import timezone

from apps.activation.models import OnboardingProfile
from apps.activation.sample import SAMPLE_Q
from apps.common.exceptions import InvalidTransitionError, ValidationError

logger = logging.getLogger(__name__)

# (channel, status, escalated, disposition, minutes, script, handoff_reason, outcome, quality)
_SCRIPTS = [
    (
        "voice",
        "completed",
        False,
        "",
        3,
        "Caller asked for branch opening hours; answered from knowledge.",
        None,
        "resolved",
        92,
    ),
    (
        "voice",
        "completed",
        True,
        "resolved",
        6,
        "Caller reported a stolen card; verified and handed to the card team.",
        "customer_asked_for_a_person",
        None,
        88,
    ),
    (
        "whatsapp",
        "completed",
        False,
        "",
        4,
        "Customer checked a transfer reference; agent read back the status.",
        None,
        "resolved",
        None,
    ),
    (
        "voice",
        "abandoned",
        False,
        "",
        1,
        "Caller hung up during the greeting.",
        None,
        "customer_left",
        None,
    ),
    (
        "whatsapp",
        "completed",
        True,
        "follow_up",
        9,
        "Customer disputed a charge above the AI limit; escalated with context.",
        "refund over the AI limit",
        None,
        74,
    ),
    (
        "voice",
        "completed",
        False,
        "",
        2,
        "Caller asked how to reset a PIN; agent explained the steps.",
        None,
        "resolved",
        None,
    ),
    (
        "voice",
        "completed",
        True,
        "resolved",
        7,
        "Caller failed verification twice; handed to a person.",
        "identity verification failed",
        None,
        None,
    ),
    (
        "whatsapp",
        "completed",
        False,
        "",
        3,
        "Customer asked about delivery of a new card; answered from knowledge.",
        None,
        "resolved",
        None,
    ),
    (
        "voice",
        "failed",
        False,
        "",
        1,
        "Agent could not find an answer and the caller gave up.",
        None,
        "unresolved",
        None,
    ),
    (
        "voice",
        "completed",
        False,
        "",
        5,
        "Caller updated their contact address after verification.",
        None,
        "resolved",
        95,
    ),
]


def _seed(organisation_id) -> int:
    """Create the sample conversations and return how many there are.

    Does nothing when samples already exist, so pressing the button twice is safe.
    Every row is marked ``is_sample``, which is how reports leave them out and how
    they are found again.
    """

    from apps.contact_centres.models import ContactCentre, Queue
    from apps.interactions.models import (
        Interaction,
        InteractionAssignment,
        InteractionSummary,
        QualityEvaluation,
    )
    from apps.voice_agents.models import VoiceSession

    existing = Interaction.objects.filter(organisation_id=organisation_id).filter(
        SAMPLE_Q
    )
    if existing.exists():
        return existing.count()

    centre = (
        ContactCentre.objects.filter(organisation_id=organisation_id)
        .order_by("created_at")
        .first()
    )
    if centre is None:
        raise ValidationError("Create a contact centre before adding sample data.")

    queue = (
        Queue.objects.filter(organisation_id=organisation_id)
        .order_by("created_at")
        .first()
    )

    now = timezone.now()
    created = 0

    with transaction.atomic():
        for index, row in enumerate(_SCRIPTS):
            (
                channel,
                status,
                escalated,
                disposition,
                minutes,
                script,
                reason,
                outcome,
                quality,
            ) = row

            start = now - timedelta(hours=6 + index * 13)
            meta = {"is_sample": True, "sample_script": script}

            if outcome:
                meta["ai_outcome"] = outcome
            if reason:
                meta["escalation_reason"] = reason

            interaction = Interaction.objects.create(
                organisation_id=organisation_id,
                contact_centre=centre,
                queue=queue if escalated else None,
                channel=channel,
                direction="inbound",
                status=status,
                is_simulation=False,
                metadata=meta,
                started_at=start,
                answered_at=start + timedelta(seconds=4),
                ended_at=start + timedelta(minutes=minutes),
                disposition_code=disposition,
                ai_enrichment_status="completed",
                customer_ref=f"sample-{index + 1}",
            )

            trace = [{"event": "greeting", "summary": "Agent greeted the customer"}]
            trace.append({"event": "turn", "summary": script})

            if reason:
                trace.append({"handoff_reason": reason})

            VoiceSession.objects.create(
                organisation_id=organisation_id,
                interaction=interaction,
                status=VoiceSession.Status.ENDED,
                started_at=start,
                ended_at=interaction.ended_at,
                decision_trace=trace,
                termination_reason="sample",
            )

            if escalated:
                InteractionAssignment.objects.create(
                    interaction=interaction,
                    queue=queue,
                    status=InteractionAssignment.Status.ENDED,
                    assigned_at=start + timedelta(minutes=1),
                    ended_at=interaction.ended_at,
                    reason="sample",
                )

            InteractionSummary.objects.create(
                organisation_id=organisation_id,
                interaction=interaction,
                status=InteractionSummary.Status.COMPLETED,
                summary=script,
                executive_summary=f"Sample: {script}",
                model_name="sample",
            )

            if quality is not None:
                QualityEvaluation.objects.create(
                    organisation_id=organisation_id,
                    interaction=interaction,
                    rubric_key="sample_review",
                    total_score=quality,
                    score_breakdown={
                        "greeting": 1,
                        "accuracy": round(quality / 100, 2),
                        "sample": True,
                    },
                )

            created += 1

    return created


def _remove(organisation_id) -> int:
    from apps.interactions.models import Interaction, InteractionEvent
    from apps.voice_agents.models import VoiceSession, VoiceToolInvocation

    rows = Interaction.objects.filter(organisation_id=organisation_id).filter(SAMPLE_Q)
    ids = list(rows.values_list("id", flat=True))

    with transaction.atomic():
        # PROTECT relations first; summaries, assignments and reviews cascade.
        VoiceToolInvocation.objects.filter(interaction_id__in=ids).delete()
        VoiceSession.objects.filter(interaction_id__in=ids).delete()
        InteractionEvent.objects.filter(interaction_id__in=ids).delete()
        Interaction.objects.filter(id__in=ids).delete()

    return len(ids)


async def enable_sample_mode(organisation_id) -> int:
    from apps.interactions.models import Interaction

    real = Interaction.objects.filter(
        organisation_id=organisation_id, is_simulation=False
    ).exclude(SAMPLE_Q)
    if await real.aexists():
        raise InvalidTransitionError(
            "This workspace already has real conversations, so sample data is off."
        )

    count = await sync_to_async(_seed, thread_sensitive=True)(organisation_id)
    profile, _ = await OnboardingProfile.objects.aget_or_create(
        organisation_id=organisation_id
    )
    profile.sample_mode = True
    profile.sample_enabled_at = profile.sample_enabled_at or timezone.now()
    profile.sample_auto_off_at = None
    await profile.asave(
        update_fields=[
            "sample_mode",
            "sample_enabled_at",
            "sample_auto_off_at",
            "updated_at",
        ]
    )

    return count


async def remove_sample_data(organisation_id) -> int:
    removed = await sync_to_async(_remove, thread_sensitive=True)(organisation_id)
    await OnboardingProfile.objects.filter(organisation_id=organisation_id).aupdate(
        sample_mode=False, updated_at=timezone.now()
    )
    logger.info("sample data removed org=%s rows=%s", organisation_id, removed)

    return removed

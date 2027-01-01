"""Status changes of a direct call, each in one short transaction.

    ringing -> in_progress -> wrap_up -> completed
    ringing -> failed (busy, no answer, cancelled, or it could not be placed)

``metadata.dial_outcome`` says why an unanswered call ended. Only an answered call
reaches wrap-up, so only answered calls are summarised and graded.
"""

from typing import Literal

from django.utils import timezone

from apps.common.db import atomic_core
from apps.common.outbox import write_outbox_event
from apps.interactions.models import Interaction
from apps.voice_agents.models import VoiceSession

DialOutcome = Literal["busy", "no_answer", "failed", "cancelled"]
# What the voice worker reports: the same, or that the call connected or finished.
CallOutcome = DialOutcome | Literal["answered", "ended"]


@atomic_core
def mark_answered(*, interaction_id) -> bool:
    """False when the call is no longer ringing, so repeats change nothing."""

    call = Interaction.objects.select_for_update().get(pk=interaction_id)
    if call.status != Interaction.Status.RINGING:
        return False

    call.status = Interaction.Status.IN_PROGRESS
    call.answered_at = timezone.now()
    call.save(update_fields=["status", "answered_at", "updated_at"])
    VoiceSession.objects.filter(
        interaction=call, status=VoiceSession.Status.INITIALIZING
    ).update(status=VoiceSession.Status.ACTIVE, updated_at=timezone.now())
    _announce(call, "interaction.in_progress")

    return True


@atomic_core
def close_unanswered(*, interaction_id, outcome: DialOutcome) -> bool:
    """False when the call was answered or already closed."""

    call = Interaction.objects.select_for_update().get(pk=interaction_id)
    if call.status != Interaction.Status.RINGING:
        return False

    now = timezone.now()
    call.status = Interaction.Status.FAILED
    call.ended_at = now
    call.metadata = {**(call.metadata or {}), "dial_outcome": outcome}
    call.save(update_fields=["status", "ended_at", "metadata", "updated_at"])

    VoiceSession.objects.filter(interaction=call).exclude(
        status=VoiceSession.Status.ENDED
    ).update(
        status=VoiceSession.Status.ENDED,
        ended_at=now,
        termination_reason=outcome,
        updated_at=now,
    )

    _announce(call, "interaction.failed", reason=outcome)

    return True


def _announce(call: Interaction, event_type: str, **extra) -> None:
    write_outbox_event(
        organisation=call.organisation,
        aggregate_type="interaction",
        aggregate_id=call.id,
        event_type=event_type,
        payload={
            "channel": call.channel,
            "direction": call.direction,
            "status": call.status,
            **extra,
        },
        correlation_id=call.correlation_id,
    )

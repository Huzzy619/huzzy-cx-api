"""Interaction lifecycle tasks.

These tasks are dispatched by the outbox publisher after the transaction that
wrote the domain event commits, never directly from the request path.
"""

from asgiref.sync import async_to_sync

from apps.common.tasks import shared_task


@shared_task(
    autoretry_for=(TimeoutError, ConnectionError),
    retry_backoff=True,
    retry_jitter=True,
    max_retries=4,
)
def process_ended_interaction(interaction_id: str) -> None:
    from apps.interactions.models import Interaction
    from apps.interactions.services.lifecycle.events import mark_completed

    interaction = Interaction.objects.filter(pk=interaction_id).first()
    if interaction is None or interaction.is_terminal:
        return

    if interaction.status not in {
        Interaction.Status.ENDED,
        Interaction.Status.PROCESSING,
    }:
        return

    mark_completed.sync(interaction_id=interaction.id)


@shared_task(
    autoretry_for=(TimeoutError, ConnectionError),
    retry_backoff=True,
    retry_jitter=True,
    max_retries=6,
)
def verify_recording_object(interaction_id: str) -> None:
    """Re-check MinIO after egress upload lag (end-session often races completion)."""

    from apps.interactions.models import CallRecording, Interaction
    from apps.interactions.services.transcripts.artifacts import (
        mark_recording_available,
    )

    interaction = Interaction.objects.filter(pk=interaction_id).first()
    if interaction is None:
        return

    recording = (
        CallRecording.objects.filter(interaction=interaction)
        .exclude(status=CallRecording.Status.PURGED)
        .order_by("-created_at")
        .first()
    )
    if recording is None:
        return
    if recording.status == CallRecording.Status.AVAILABLE:
        return

    updated = async_to_sync(mark_recording_available)(
        interaction=interaction, verify_object=True
    )
    if updated is None or updated.status != CallRecording.Status.AVAILABLE:
        raise TimeoutError("recording object not in MinIO yet")


@shared_task
def expire_stale_offers() -> int:
    """Return unanswered offers to the queue after OFFER_TIMEOUT_SECONDS (INT-62)."""

    from apps.routing.services.desk import expire_stale_offers as sweep

    return async_to_sync(sweep)()


@shared_task
def close_orphaned_interventions() -> int:
    """Close supervisor interventions whose call ended without a stop (S26)."""

    from apps.agents.services.intervention import close_orphaned_interventions as sweep

    return async_to_sync(sweep)()


@shared_task
def requeue_dropped_call(room_name: str, agent_id: str, left_at: float) -> str:
    """Re-route a call whose agent's phone never came back in the grace (M07)."""

    from apps.routing.calls import requeue_if_not_back

    return async_to_sync(requeue_if_not_back)(room_name, agent_id, left_at)


@shared_task
def publish_floor_metrics(organisation_id: str) -> None:
    """Send the coalesced live floor to supervisors (M09)."""

    from apps.routing.floor_live import publish_metrics

    async_to_sync(publish_metrics)(organisation_id)


@shared_task
def alert_sla_breaches() -> int:
    """Alert supervisors about queues past their wait target (M09)."""

    from apps.routing.floor_live import alert_sla_breaches as check

    return async_to_sync(check)()


@shared_task
def sync_queue_live_activities() -> dict:
    """Start, update and end queue breach Live Activities on iPhones (M12)."""

    from apps.notifications.services.delivery.live_activity import sync_queue_activities

    return async_to_sync(sync_queue_activities)()


@shared_task
def check_ring_delivered(assignment_id: str) -> str:
    """Move a voice offer on if none of the agent's phones showed the ring (M08)."""

    from apps.routing.rings import check_delivered

    return async_to_sync(check_delivered)(assignment_id)

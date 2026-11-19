"""Voice session events, hangup, and worker credentials."""

from asgiref.sync import sync_to_async
from django.db import IntegrityError
from django.utils import timezone

from apps.common.db import atomic_core
from apps.common.exceptions import PermissionDeniedError, ValidationError
from apps.common.outbox import write_outbox_event
from apps.interactions.models import InteractionEvent
from apps.voice_agents.models import (
    VoiceSession,
)


async def record_voice_session_event(
    *,
    session: VoiceSession,
    event_type: str,
    source_event_id: str,
    occurred_at=None,
    payload: dict | None = None,
) -> InteractionEvent:
    event, created, interaction = await _store_session_event(
        session_id=session.pk,
        event_type=event_type,
        source_event_id=source_event_id,
        occurred_at=occurred_at,
        payload=payload,
    )
    if created and event_type == "voice_session.report":
        from apps.interactions.services.artifacts import persist_transcript_from_report

        report = payload if isinstance(payload, dict) else {}
        usage = report.get("usage") if isinstance(report.get("usage"), dict) else None
        await persist_transcript_from_report(
            interaction=interaction, report=report, usage=usage
        )
    return event


@atomic_core
def _store_session_event(
    *,
    session_id,
    event_type: str,
    source_event_id: str,
    occurred_at=None,
    payload: dict | None = None,
):
    session = VoiceSession.objects.select_related("organisation", "interaction").get(
        pk=session_id
    )
    try:
        event, created = InteractionEvent.objects.get_or_create(
            source=InteractionEvent.Source.VOICE_AGENT,
            source_scope=str(session.id),
            source_event_id=source_event_id,
            defaults={
                "organisation": session.organisation,
                "interaction": session.interaction,
                "event_type": event_type,
                "occurred_at": occurred_at,
                "payload": payload or {},
            },
        )
    except IntegrityError:
        event = InteractionEvent.objects.get(
            source=InteractionEvent.Source.VOICE_AGENT,
            source_scope=str(session.id),
            source_event_id=source_event_id,
        )
        return event, False, session.interaction

    if created and event_type in {"voice_session.report", "voice_session.usage"}:
        from apps.interactions.services.artifacts import merge_usage_into_metadata

        body = payload if isinstance(payload, dict) else {}
        usage = body.get("usage") if event_type == "voice_session.report" else body
        merge_usage_into_metadata.sync(
            interaction=session.interaction,
            usage=usage if isinstance(usage, dict) else None,
        )
    return event, created, session.interaction


def _complete_interaction(interaction_id):
    """Walk a normal hangup to COMPLETED and publish the completion event.

    Returns the interaction when the hangup was new, so the caller can run the
    recording follow-ups after commit.
    """

    from apps.interactions.models import Interaction
    from apps.interactions.services.events import mark_completed
    from apps.interactions.state import TERMINAL_STATES, is_transition_allowed

    locked = Interaction.objects.select_for_update().get(pk=interaction_id)
    if locked.status in TERMINAL_STATES:
        return None

    # Ensure post-call enrichment runs for voice/sim hangups.
    if locked.ai_enrichment_status in (
        Interaction.AIEnrichmentStatus.NOT_APPLICABLE,
        "",
    ):
        locked.ai_enrichment_status = Interaction.AIEnrichmentStatus.PENDING
        locked.save(update_fields=["ai_enrichment_status", "updated_at"])

    steps = (
        Interaction.Status.ENDED,
        Interaction.Status.WRAP_UP,
        Interaction.Status.PROCESSING,
    )
    event_types = {
        Interaction.Status.ENDED: "interaction.ended",
        Interaction.Status.WRAP_UP: "interaction.wrap_up",
    }
    for _ in range(4):
        locked.refresh_from_db()
        if locked.status in TERMINAL_STATES:
            return locked
        if is_transition_allowed(locked.status, Interaction.Status.COMPLETED):
            mark_completed.sync(interaction_id=locked.id)
            return locked
        stepped = False
        for step in steps:
            if not is_transition_allowed(locked.status, step):
                continue
            locked.status = step
            fields = ["status", "updated_at"]
            if step == Interaction.Status.ENDED and locked.ended_at is None:
                locked.ended_at = timezone.now()
                fields.append("ended_at")
            locked.save(update_fields=fields)
            event_type = event_types.get(step)
            if event_type:
                write_outbox_event(
                    organisation=locked.organisation,
                    aggregate_type="interaction",
                    aggregate_id=locked.id,
                    event_type=event_type,
                    payload={
                        "channel": locked.channel,
                        "direction": locked.direction,
                        "status": locked.status,
                    },
                    correlation_id=locked.correlation_id,
                )
            stepped = True
            break
        if not stepped:
            return locked
    return locked


async def end_voice_session(*, session: VoiceSession, reason: str = "") -> VoiceSession:
    ended, hung_up = await _end_session(session_id=session.pk, reason=reason)
    if hung_up is not None:
        await _after_hangup(hung_up)
    return ended


async def _after_hangup(interaction) -> None:
    """Best-effort recording follow-ups; both talk to external services."""

    from apps.interactions.services.artifacts import mark_recording_available

    try:
        await mark_recording_available(interaction=interaction, verify_object=True)
    except Exception:
        pass
    # Egress often finishes uploading after hangup — retry shortly.
    try:
        from workers.interaction_tasks import verify_recording_object

        await sync_to_async(verify_recording_object.apply_async)(
            args=[str(interaction.id)], countdown=15
        )
    except Exception:
        pass


@atomic_core
def _end_session(*, session_id, reason: str):
    locked = VoiceSession.objects.select_for_update().get(pk=session_id)
    if locked.status == VoiceSession.Status.ENDED:
        return locked, None
    locked.status = VoiceSession.Status.ENDED
    locked.ended_at = timezone.now()
    locked.termination_reason = reason
    locked.save(
        update_fields=["status", "ended_at", "termination_reason", "updated_at"]
    )
    write_outbox_event(
        organisation=locked.organisation,
        aggregate_type="voice_session",
        aggregate_id=locked.id,
        event_type="voice_session.ended",
        payload={"reason": reason},
    )
    hung_up = None
    if reason not in {"failed", "error", "abandoned"}:
        hung_up = _complete_interaction(locked.interaction_id)
    return locked, hung_up


async def issue_session_worker_credential(
    *,
    session_id,
    principal,
    room_name: str = "",
) -> dict:
    """Mint a short-lived credential bound to one live voice session.

    The issuing principal (the bootstrap worker) must not cross tenants or
    agent boundaries: the minted token can only ever drive the session it was
    issued for.
    """

    from apps.voice_agents.permissions import VoiceWorkerPrincipal
    from apps.voice_agents.tokens import issue_voice_worker_token

    session = await (
        VoiceSession.objects.select_related("voice_agent_version")
        .filter(id=session_id)
        .afirst()
    )
    if session is None:
        raise ValidationError("Voice session not found.")
    if session.status not in (
        VoiceSession.Status.INITIALIZING,
        VoiceSession.Status.ACTIVE,
    ):
        raise ValidationError("Voice session is not live.")

    version = session.voice_agent_version
    if version is None:
        raise ValidationError("Voice session missing agent version.")
    agent_id = version.voice_agent_id
    if (
        isinstance(principal, VoiceWorkerPrincipal)
        and principal.organisation_id is not None
        and principal.voice_agent_id is not None
    ):
        if str(principal.organisation_id) != str(session.organisation_id):
            raise PermissionDeniedError("Credential crosses tenant boundaries.")
        if str(principal.voice_agent_id) != str(agent_id):
            raise PermissionDeniedError("Credential crosses agent boundaries.")
        if room_name and session.room_name and room_name != session.room_name:
            raise ValidationError("Room name does not match the session.")

    token, expires_at = issue_voice_worker_token(
        organisation_id=session.organisation_id,
        voice_agent_id=agent_id,
        session_id=session.id,
        room_name=room_name or session.room_name,
    )
    return {
        "token": token,
        "expires_at": expires_at,
        "organisation_id": session.organisation_id,
        "voice_agent_id": agent_id,
        "session_id": session.id,
        "room_name": room_name or session.room_name,
    }

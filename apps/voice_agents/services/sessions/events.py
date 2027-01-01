"""Voice session events, hangup, and worker credentials."""

from datetime import timedelta

from asgiref.sync import sync_to_async
from django.db import IntegrityError
from django.utils import timezone

from apps.common.db import atomic_core
from apps.common.exceptions import PermissionDeniedError, ValidationError
from apps.common.outbox import write_outbox_event
from apps.interactions.models import InteractionEvent
from apps.interactions.origin import DIRECT_CALL, is_direct_call
from apps.interactions.services.transcripts.human_transcript import (
    REPORTED,
    store_human_report,
)
from apps.voice_agents.models import (
    VoiceSession,
)

# The worker moved the caller to call_transfer_number with SIP REFER.
CALL_TRANSFERRED = "voice.call_transferred"


async def record_voice_session_event(
    *,
    session: VoiceSession,
    event_type: str,
    source_event_id: str,
    occurred_at=None,
    payload: dict | None = None,
) -> InteractionEvent:
    """Save an event from the voice worker and act on it the first time.

    The worker may send an event twice. The follow-ups (saving the transcript, a
    person's report, a transfer) run only when the event is new.
    """

    event, created, interaction = await _store_session_event(
        session_id=session.pk,
        event_type=event_type,
        source_event_id=source_event_id,
        occurred_at=occurred_at,
        payload=payload,
    )
    if created and event_type == "voice_session.report":
        from apps.interactions.services.transcripts.artifacts import (
            persist_transcript_from_report,
        )

        report = payload if isinstance(payload, dict) else {}
        usage = report.get("usage") if isinstance(report.get("usage"), dict) else None
        await persist_transcript_from_report(
            interaction=interaction, report=report, usage=usage
        )

    if created and event_type == REPORTED:
        await store_human_report(interaction)

    if created and event_type == CALL_TRANSFERRED:
        # A cold transfer is a handoff: a workflow takes its handoff edge.
        from apps.voice_agents.tools import on_handoff

        transfer = payload if isinstance(payload, dict) else {}
        await on_handoff(
            session=session,
            reason=str(transfer.get("reason") or "transferred to a phone"),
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
    """Save the event once and say whether it was new.

    Two copies arriving together can both try to insert. The loser reads the
    winner's row. Usage is added up in the same transaction, so a repeat cannot
    count it twice.
    """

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
        from apps.interactions.services.transcripts.artifacts import (
            merge_usage_into_metadata,
        )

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
    from apps.interactions.services.lifecycle.events import mark_completed
    from apps.interactions.state import TERMINAL_STATES, is_transition_allowed
    from apps.public_demo.origin import is_demo_call

    locked = Interaction.objects.select_for_update().get(pk=interaction_id)
    if locked.status in TERMINAL_STATES:
        return None

    # Ensure post-call enrichment runs for voice/sim hangups. Nobody reads the
    # summary of a visitor's call on the home page, so those have none.
    if not is_demo_call(locked) and locked.ai_enrichment_status in (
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
    """The call is over: the caller left, or the platform ended it."""

    handed_off = await VoiceSession.objects.filter(
        pk=session.pk, ai_leg_ended_at__isnull=False
    ).aexists()
    if handed_off:
        return await end_human_leg(session=session, reason=reason)

    ended, hung_up = await _end_session(session_id=session.pk, reason=reason)
    if hung_up is not None:
        await _after_hangup(hung_up)

    return ended


@atomic_core
def end_quiet_conversation(*, interaction_id, session_id, reason: str) -> None:
    """Finish a chat nobody is writing in. It has no recording to follow up."""

    if session_id is not None:
        _close_session(
            VoiceSession.objects.select_for_update().get(pk=session_id), reason
        )
    _complete_interaction(interaction_id)


async def end_worker_leg(*, session: VoiceSession, reason: str = "") -> VoiceSession:
    """The assistant's job finished.

    After a handoff that is only the assistant leaving. Otherwise it is the end
    of the call. It completes the interaction even when a hang-up webhook got
    here first, because only now is the worker's transcript stored.
    """

    ended, hung_up = await _end_worker_session(session_id=session.pk, reason=reason)
    if hung_up is not None:
        await _after_hangup(hung_up)

    return ended


async def end_human_leg(*, session: VoiceSession, reason: str = "") -> VoiceSession:
    """A handed-off call lost its caller: the agent now has after-call work."""

    ended, hung_up = await _end_human_leg(session_id=session.pk, reason=reason)
    if hung_up is not None:
        await _after_hangup(hung_up)

    return ended


async def mark_ai_leg_ended(*, interaction_id) -> None:
    await (
        VoiceSession.objects.filter(
            interaction_id=interaction_id, ai_leg_ended_at__isnull=True
        )
        .exclude(status__in=[VoiceSession.Status.ENDED, VoiceSession.Status.FAILED])
        .aupdate(ai_leg_ended_at=timezone.now())
    )


async def _after_hangup(interaction) -> None:
    """Best-effort recording follow-ups; both talk to external services."""

    from apps.interactions.services.transcripts.artifacts import (
        mark_recording_available,
    )

    if await VoiceSession.objects.filter(
        interaction_id=interaction.pk, engine_provider="text"
    ).aexists():
        return  # a chat has no recording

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


_NOT_A_HANGUP = {"failed", "error", "abandoned"}


def _close_session(locked: VoiceSession, reason: str) -> bool:
    """Mark the locked session ended. False when it already was."""

    if locked.status == VoiceSession.Status.ENDED:
        return False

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

    return True


@atomic_core
def _end_session(*, session_id, reason: str):
    locked = VoiceSession.objects.select_for_update().get(pk=session_id)
    if not _close_session(locked, reason):
        return locked, None

    hung_up = None

    if reason not in _NOT_A_HANGUP:
        hung_up = _complete_interaction(locked.interaction_id)

    return locked, hung_up


@atomic_core
def _end_worker_session(*, session_id, reason: str):
    locked = VoiceSession.objects.select_for_update().get(pk=session_id)
    if locked.ai_leg_ended_at is not None:
        return locked, None

    _close_session(locked, reason)
    hung_up = None

    if reason not in _NOT_A_HANGUP:
        # None again once the interaction is terminal, so repeats are no-ops.
        hung_up = _complete_interaction(locked.interaction_id)

    return locked, hung_up


@atomic_core
def _end_human_leg(*, session_id, reason: str):
    from apps.interactions.models import Interaction
    from apps.interactions.state import is_transition_allowed

    locked = VoiceSession.objects.select_for_update().get(pk=session_id)
    closed = _close_session(locked, reason)
    interaction = Interaction.objects.select_for_update().get(pk=locked.interaction_id)
    target = Interaction.Status.WRAP_UP
    # The webhooks may already have marked the session ended, so the interaction
    # decides whether this is the first notice.
    if interaction.status == Interaction.Status.IN_PROGRESS and is_transition_allowed(
        interaction.status, target
    ):
        interaction.status = target
        fields = ["status", "updated_at"]

        if interaction.ended_at is None:
            interaction.ended_at = timezone.now()
            fields.append("ended_at")

        if interaction.ai_enrichment_status in (
            Interaction.AIEnrichmentStatus.NOT_APPLICABLE,
            "",
        ):
            interaction.ai_enrichment_status = Interaction.AIEnrichmentStatus.PENDING
            fields.append("ai_enrichment_status")

        interaction.save(update_fields=fields)

        write_outbox_event(
            organisation=interaction.organisation,
            aggregate_type="interaction",
            aggregate_id=interaction.id,
            event_type="interaction.wrap_up",
            payload={
                "channel": interaction.channel,
                "direction": interaction.direction,
                "status": interaction.status,
            },
            correlation_id=interaction.correlation_id,
        )

        return locked, interaction

    return locked, interaction if closed else None


# How long after a hang-up a starting worker may still ask for its credential.
_ENDED_GRACE = timedelta(minutes=5)
# The voice worker stops listening to people after the same four hours.
LONGEST_PERSON_CALL_SECONDS = 4 * 60 * 60


def _just_ended(session: VoiceSession) -> bool:
    """The caller hung up before the worker finished starting.

    The worker still has to report the end, or the interaction never completes.
    """

    return (
        session.status == VoiceSession.Status.ENDED
        and session.ai_leg_ended_at is None
        and session.ended_at is not None
        and timezone.now() - session.ended_at < _ENDED_GRACE
    )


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
    from apps.voice_agents.tokens import (
        issue_voice_worker_token,
        voice_worker_token_ttl_seconds,
    )

    session = await (
        VoiceSession.objects.select_related("voice_agent_version", "interaction")
        .filter(id=session_id)
        .afirst()
    )
    if session is None:
        raise ValidationError("Voice session not found.")

    if session.status not in (
        VoiceSession.Status.INITIALIZING,
        VoiceSession.Status.ACTIVE,
    ) and not _just_ended(session):
        raise ValidationError("Voice session is not live.")

    version = session.voice_agent_version
    direct = is_direct_call(session.interaction)
    if version is None and not direct:
        raise ValidationError("Voice session missing agent version.")

    # A direct call has no AI agent; the token is still bound to its session.
    agent_id = version.voice_agent_id if version else DIRECT_CALL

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

    # A call may run longer than the default lifetime, and the worker still has
    # to run tools and report the end of it.
    config = (version.config if version else None) or {}
    longest_call = int(config.get("max_call_seconds") or 600)

    if session.ai_leg_ended_at is not None:
        # People have the call, and nothing cuts them off at the agent's limit.
        longest_call = LONGEST_PERSON_CALL_SECONDS

    token, expires_at = issue_voice_worker_token(
        ttl_seconds=max(voice_worker_token_ttl_seconds(), longest_call + 300),
        organisation_id=session.organisation_id,
        voice_agent_id=agent_id,
        session_id=session.id,
        room_name=room_name or session.room_name,
    )

    return {
        "token": token,
        "expires_at": expires_at,
        "organisation_id": session.organisation_id,
        "voice_agent_id": version.voice_agent_id if version else None,
        "session_id": session.id,
        "room_name": room_name or session.room_name,
    }

"""LiveKit SIP webhook ingress.

LiveKit has already created the room and the SIP participant. This service
records one Interaction per ``sip.callID`` and stores the room name LiveKit
assigned. It does not rename the room.
"""

from dataclasses import dataclass

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.common.cache import cache
from apps.common.db import atomic_core
from apps.common.exceptions import NotFoundError
from apps.common.outbox import write_outbox_event
from apps.contact_centres.models import ChannelConnection
from apps.interactions.models import Interaction
from apps.interactions.services.events import (
    ApplyOutcome,
    DomainEventInput,
    apply_interaction_event,
)
from apps.telephony.models import InboundDid, SipTrunk
from apps.telephony.ports import CanonicalVoiceEvent
from apps.telephony.services.events import IngestOutcome, IngestSummary
from apps.telephony.services.livekit_control import get_livekit_control
from apps.voice_agents.models import VoiceSession


async def ingest_livekit_events(*, events: list[CanonicalVoiceEvent]) -> IngestSummary:
    accepted = 0
    duplicates = 0
    outcomes: list[IngestOutcome] = []
    for event in events:
        if not await _claim_event(event.provider_event_id):
            duplicates += 1
            continue
        try:
            outcome = await _ingest_one(event)
        except Exception:
            await _release_event(event.provider_event_id)
            raise
        outcomes.append(outcome)
        if outcome.duplicate:
            duplicates += 1
        else:
            accepted += 1
    return IngestSummary(
        accepted=accepted, duplicates=duplicates, outcomes=tuple(outcomes)
    )


async def _ingest_one(event: CanonicalVoiceEvent) -> IngestOutcome:
    if event.event_type == "call.initiated":
        return await _open_call(event)
    if event.event_type == "call.ended":
        outcome = await _end_call(event)
        await _signal_workflow_agent_on_end(event)
        return outcome
    if event.event_type == "recording.ready":
        return await _recording_ready(event)
    raise NotFoundError("Unsupported LiveKit telephony event.")


async def _signal_workflow_agent_on_end(event: CanonicalVoiceEvent) -> None:
    session = await (
        VoiceSession.objects.filter(
            engine_provider="livekit",
            room_name=event.room_name,
            workflow_run_id__isnull=False,
        )
        .order_by("-created_at")
        .afirst()
    )
    if session is None:
        return
    from apps.workflows.services.agent_session import complete_agent_session

    try:
        await complete_agent_session(
            organisation_id=session.organisation_id,
            interaction_id=session.interaction_id,
            workflow_run_id=session.workflow_run_id,
            exit_reason="end_interaction",
        )
    except Exception:
        # Hangup must still succeed if Temporal is down; outbox/reconcile later.
        pass


async def _recording_ready(event: CanonicalVoiceEvent) -> IngestOutcome:
    """Mark CallRecording available once LiveKit egress finishes uploading.

    Not a transaction: confirming the upload is an object-store request.
    """

    from apps.interactions.services.artifacts import (
        mark_recording_available,
        recording_object_key,
    )

    raw = event.raw_event or {}
    egress = raw.get("egressInfo") or raw.get("egress_info") or {}
    filepath = ""
    if isinstance(egress, dict):
        from apps.telephony.providers.livekit import _egress_filepath

        filepath = _egress_filepath(egress)

    interaction = None
    egress_id = str(
        (egress or {}).get("egressId")
        or (egress or {}).get("egress_id")
        or event.provider_call_id
        or ""
    )
    if egress_id:
        session = await (
            VoiceSession.objects.select_related("interaction")
            .filter(egress_id=egress_id)
            .order_by("-created_at")
            .afirst()
        )
        if session is not None:
            interaction = session.interaction

    if interaction is None and filepath:
        # filepath like recordings/<interaction_id>.ogg
        name = filepath.rsplit("/", 1)[-1]
        stem = name.rsplit(".", 1)[0]
        interaction = await Interaction.objects.filter(id=stem).afirst()

    if interaction is None and event.room_name:
        session = await (
            VoiceSession.objects.select_related("interaction")
            .filter(room_name=event.room_name)
            .order_by("-created_at")
            .afirst()
        )
        if session is not None:
            interaction = session.interaction

    if interaction is None:
        raise NotFoundError(
            "recording.ready: interaction not found",
            egress_id=egress_id,
            room_name=event.room_name,
            filepath=filepath,
        )

    duration = None
    if isinstance(egress, dict):
        for key in ("duration", "durationNs", "duration_ns"):
            if egress.get(key) is not None:
                try:
                    raw_dur = float(egress[key])
                    duration = (
                        int(raw_dur / 1_000_000_000)
                        if key.endswith("Ns") or key.endswith("_ns")
                        else int(raw_dur)
                    )
                except TypeError, ValueError:
                    duration = None
                break

    # Ensure object_key matches our convention even if filepath differs slightly.
    expected = recording_object_key(interaction.id)
    recording = await mark_recording_available(
        interaction=interaction,
        duration_seconds=duration,
        verify_object=True,
    )
    if recording is not None and not recording.object_key:
        recording.object_key = expected
        await recording.asave(update_fields=["object_key", "updated_at"])

    return IngestOutcome(
        interaction=interaction,
        outcome=ApplyOutcome.APPLIED,
        interaction_created=False,
    )


@dataclass(frozen=True)
class _OpenedCall:
    outcome: IngestOutcome
    session: VoiceSession
    connection: ChannelConnection
    voice_agent_version_id: str
    start_egress: bool
    did_id: object | None = None
    workflow_definition_id: object | None = None
    organisation_id: object | None = None


async def _open_call(event: CanonicalVoiceEvent) -> IngestOutcome:
    opened = await _record_open_call(event)
    if opened.workflow_definition_id and opened.organisation_id:
        from uuid import UUID

        from apps.workflows.services.ingress_bind import maybe_start_bound_run

        wf_id = opened.workflow_definition_id
        workflow_definition_id = (
            wf_id if isinstance(wf_id, UUID) else UUID(str(wf_id)) if wf_id else None
        )
        await maybe_start_bound_run(
            organisation_id=opened.organisation_id,
            workflow_definition_id=workflow_definition_id,
            has_simple_agent=bool(opened.voice_agent_version_id),
            interaction_id=opened.outcome.interaction.id,
            trigger_event="inbound.voice",
            extra_state={"channel": "voice"},
        )
    await _attach_hooks(opened=opened, room_name=event.room_name)
    return opened.outcome


@atomic_core
def _record_open_call(event: CanonicalVoiceEvent) -> _OpenedCall:
    did = (
        InboundDid.objects.select_related(
            "organisation",
            "trunk",
            "channel_connection",
            "channel_connection__contact_centre",
            "voice_agent_version",
            "workflow_definition",
        )
        .filter(
            e164=event.to_number or "",
            status=InboundDid.Status.ACTIVE,
            trunk__status=SipTrunk.Status.ACTIVE,
        )
        .first()
    )
    if did is None:
        raise NotFoundError(
            "Unknown DID.",
            to_number=event.to_number or "",
        )

    connection = did.channel_connection
    occurred_at = parse_datetime(event.occurred_at) if event.occurred_at else None
    interaction, created = _get_or_create_interaction(
        connection=connection,
        provider_call_id=event.provider_call_id,
        from_number=event.from_number or "",
        to_number=event.to_number or "",
        causation_id=event.provider_event_id,
    )
    session = _get_or_create_session(
        did=did,
        interaction=interaction,
        room_name=event.room_name,
        started_at=occurred_at,
    )
    result = apply_interaction_event.sync(
        interaction_id=interaction.id,
        event=DomainEventInput(
            source="provider",
            source_scope=str(connection.id),
            source_event_id=event.provider_event_id,
            event_type=event.event_type,
            occurred_at=occurred_at,
            payload=event.raw_event,
            correlation_id=interaction.correlation_id,
        ),
    )
    version_id = did.voice_agent_version_id or session.voice_agent_version_id
    return _OpenedCall(
        outcome=IngestOutcome(
            interaction=interaction,
            outcome=result.outcome if not created else ApplyOutcome.APPLIED,
            interaction_created=created,
        ),
        session=session,
        connection=connection,
        voice_agent_version_id=str(version_id) if version_id else "",
        start_egress=_should_start_egress(session=session, interaction=interaction),
        did_id=did.id,
        workflow_definition_id=did.workflow_definition_id,
        organisation_id=did.organisation_id,
    )


@atomic_core
def _end_call(event: CanonicalVoiceEvent) -> IngestOutcome:
    session = (
        VoiceSession.objects.select_for_update(of=("self",))
        .select_related("interaction")
        .filter(engine_provider="livekit", room_name=event.room_name)
        .first()
    )
    interaction = session.interaction if session is not None else None
    if interaction is None and event.provider_call_id:
        interaction = Interaction.objects.filter(
            provider_call_id=event.provider_call_id,
            channel=Interaction.Channel.VOICE,
        ).first()
    if interaction is None:
        raise NotFoundError(
            "No interaction for this LiveKit room.",
            room_name=event.room_name,
        )

    occurred_at = parse_datetime(event.occurred_at) if event.occurred_at else None
    result = apply_interaction_event.sync(
        interaction_id=interaction.id,
        event=DomainEventInput(
            source="provider",
            source_scope=str(interaction.channel_connection_id or ""),
            source_event_id=event.provider_event_id,
            event_type="call.ended",
            occurred_at=occurred_at,
            payload=event.raw_event,
            correlation_id=interaction.correlation_id,
        ),
    )
    if session is not None and session.status not in {
        VoiceSession.Status.ENDED,
        VoiceSession.Status.FAILED,
    }:
        session.status = VoiceSession.Status.ENDED
        session.ended_at = occurred_at or timezone.now()
        session.save(update_fields=["status", "ended_at", "updated_at"])
    return IngestOutcome(
        interaction=result.interaction,
        outcome=result.outcome,
        interaction_created=False,
    )


def _get_or_create_interaction(
    *,
    connection,
    provider_call_id: str,
    from_number: str,
    to_number: str,
    causation_id: str,
) -> tuple[Interaction, bool]:
    existing = Interaction.objects.filter(
        channel_connection=connection,
        provider_call_id=provider_call_id,
    ).first()
    if existing is not None:
        return existing, False

    try:
        with transaction.atomic():
            interaction = Interaction.objects.create(
                organisation=connection.organisation,
                contact_centre=connection.contact_centre,
                channel_connection=connection,
                channel=Interaction.Channel.VOICE,
                direction=Interaction.Direction.INBOUND,
                provider_call_id=provider_call_id,
                from_number=from_number,
                to_number=to_number or connection.inbound_number,
                status=Interaction.Status.INITIATED,
            )
            write_outbox_event(
                organisation=connection.organisation,
                aggregate_type="interaction",
                aggregate_id=interaction.id,
                event_type="interaction.initiated",
                payload={
                    "channel": interaction.channel,
                    "direction": interaction.direction,
                    "provider_call_id": provider_call_id,
                },
                correlation_id=interaction.correlation_id,
                causation_id=causation_id,
            )
            return interaction, True
    except IntegrityError:
        return (
            Interaction.objects.get(
                channel_connection=connection,
                provider_call_id=provider_call_id,
            ),
            False,
        )


def _get_or_create_session(
    *,
    did: InboundDid,
    interaction: Interaction,
    room_name: str,
    started_at,
) -> VoiceSession:
    existing = VoiceSession.objects.filter(
        engine_provider="livekit",
        room_name=room_name,
    ).first()
    if existing is not None:
        return existing
    try:
        with transaction.atomic():
            return VoiceSession.objects.create(
                organisation=did.organisation,
                interaction=interaction,
                voice_agent_version=did.voice_agent_version,
                status=VoiceSession.Status.INITIALIZING,
                engine_provider="livekit",
                room_name=room_name,
                started_at=started_at or timezone.now(),
                noise_cancellation="BVCTelephony",
            )
    except IntegrityError:
        return VoiceSession.objects.get(
            engine_provider="livekit",
            room_name=room_name,
        )


def _should_start_egress(*, session: VoiceSession, interaction: Interaction) -> bool:
    """Recording starts after disclosure when required; sims default off."""

    config = {}
    if session.voice_agent_version_id:
        version = session.voice_agent_version
        config = (version.config if version is not None else None) or {}
    if not isinstance(config, dict):
        config = {}

    if interaction.is_simulation:
        return bool(config.get("simulation_recording"))

    disclosure = str(config.get("recording_disclosure") or "").strip()
    read_flag = bool(config.get("read_recording_disclosure"))
    required = bool(config.get("recording_required"))
    if required or (disclosure and read_flag):
        # Worker speaks disclosure then calls start-egress (disclosure-first).
        return False
    # Legacy / no disclosure policy: record immediately when LiveKit is up.
    return True


async def _attach_hooks(*, opened: _OpenedCall, room_name: str) -> None:
    session = opened.session
    interaction = opened.outcome.interaction
    errors: list[str] = []
    control = get_livekit_control()
    if control is None:
        errors.append("LiveKit is not configured.")
    else:
        metadata = {
            "interaction_id": str(interaction.id),
            "correlation_id": str(interaction.correlation_id),
            "provider_connection_id": opened.connection.provider_account_id,
            "provider_call_id": interaction.provider_call_id,
            "organisation_id": str(interaction.organisation_id),
            "channel": "voice",
            "room_name": room_name,
        }
        if opened.voice_agent_version_id:
            metadata["voice_agent_version_id"] = opened.voice_agent_version_id
        try:
            await control.set_room_metadata(room_name=room_name, metadata=metadata)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"metadata: {exc}")
        try:
            await control.create_agent_dispatch(
                room_name=room_name,
                agent_name=settings.VOICE_AGENT_NAME,
                metadata=metadata,
            )
        except Exception as exc:  # noqa: BLE001
            errors.append(f"dispatch: {exc}")
        if opened.start_egress:
            try:
                from apps.interactions.services.artifacts import (
                    ensure_pending_recording,
                )

                await ensure_pending_recording(interaction=interaction)
                session.egress_id = await control.start_audio_egress(
                    room_name=room_name,
                    interaction_id=str(interaction.id),
                )
            except Exception as exc:  # noqa: BLE001
                errors.append(f"egress: {exc}")
    session.hook_error = " ".join(errors)[:2000]
    await session.asave(update_fields=["egress_id", "hook_error", "updated_at"])


async def _claim_event(event_id: str) -> bool:
    if not event_id:
        return True
    timeout = int(settings_ttl())
    return await cache.aadd(_key(event_id), "1", timeout=timeout)


async def _release_event(event_id: str) -> None:
    if event_id:
        await cache.adelete(_key(event_id))


def _key(event_id: str) -> str:
    return f"telephony:webhook:livekit:{event_id}"


def settings_ttl() -> int:
    from django.conf import settings

    return int(settings.TELEPHONY_WEBHOOK_IDEMPOTENCY_TTL_SECONDS)

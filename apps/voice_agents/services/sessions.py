"""Voice agent configuration lifecycle and session services."""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from asgiref.sync import sync_to_async
from django.conf import settings
from django.db import IntegrityError
from django.utils import timezone

from apps.audit.models import record_audit_event
from apps.common.db import atomic_core
from apps.common.exceptions import (
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)
from apps.common.outbox import write_outbox_event
from apps.common.tenancy import assert_same_organisation
from apps.contact_centres.models import ChannelConnection, Queue
from apps.interactions.models import InteractionEvent
from apps.routing.bridge import mint_room_token
from apps.telephony.services.events import (
    get_or_create_interaction,
    resolve_active_voice_connection,
)
from apps.telephony.services.livekit_control import get_livekit_control
from apps.voice_agents.models import (
    IdentityVerificationAttempt,
    VoiceAgent,
    VoiceAgentVersion,
    VoiceSession,
)
from apps.voice_agents.providers import get_identity_provider
from apps.voice_agents.schemas import (
    VERIFICATION_REQUIRED_TOOLS,
    VoiceAgentConfig,
)

# ---------------------------------------------------------------------------
# Configuration lifecycle
# ---------------------------------------------------------------------------


@atomic_core
def create_voice_agent(*, organisation, contact_centre, name: str) -> VoiceAgent:
    assert_same_organisation(
        organisation=organisation,
        objects=[("contact_centre", contact_centre)],
    )
    return VoiceAgent.objects.create(
        organisation=organisation,
        contact_centre=contact_centre,
        name=name,
    )


def _parse_config(config: dict) -> VoiceAgentConfig:
    try:
        parsed = VoiceAgentConfig.model_validate(config)
        parsed.validate_tools()
    except ValueError as exc:
        raise ValidationError(f"Invalid voice agent config: {exc}") from exc
    return parsed


@atomic_core
def create_voice_agent_version(
    *, voice_agent: VoiceAgent, config: dict
) -> VoiceAgentVersion:
    _parse_config(config)
    agent = VoiceAgent.objects.select_for_update().get(pk=voice_agent.pk)
    next_version = (
        agent.versions.order_by("-version").values_list("version", flat=True).first()
        or 0
    ) + 1
    return VoiceAgentVersion.objects.create(
        voice_agent=agent,
        version=next_version,
        config=config,
        status=VoiceAgentVersion.Status.DRAFT,
    )


def validate_voice_agent_version(version: VoiceAgentVersion) -> VoiceAgentConfig:
    return _parse_config(version.config)


@atomic_core
def publish_voice_agent_version(
    *, version: VoiceAgentVersion, actor=None
) -> VoiceAgentVersion:
    locked = VoiceAgentVersion.objects.select_for_update().get(pk=version.pk)
    agent = VoiceAgent.objects.select_for_update().get(pk=locked.voice_agent_id)

    if locked.status == VoiceAgentVersion.Status.PUBLISHED:
        # Publishing is idempotent; do not create a second active version.
        return locked

    _parse_config(locked.config)

    locked.status = VoiceAgentVersion.Status.PUBLISHED
    locked.published_at = timezone.now()
    if actor is not None:
        locked.published_by_id = getattr(actor, "user_id", None) or getattr(
            actor, "id", None
        )
    locked.save(update_fields=["status", "published_at", "published_by", "updated_at"])

    agent.active_version = locked
    agent.status = VoiceAgent.Status.ACTIVE
    agent.save(update_fields=["active_version", "status", "updated_at"])

    write_outbox_event(
        organisation=agent.organisation,
        aggregate_type="voice_agent",
        aggregate_id=agent.id,
        event_type="voice_agent.published",
        payload={"version": locked.version},
    )
    return locked


@atomic_core
def archive_voice_agent(*, voice_agent: VoiceAgent) -> VoiceAgent:
    agent = VoiceAgent.objects.select_for_update().get(pk=voice_agent.pk)
    agent.status = VoiceAgent.Status.ARCHIVED
    agent.save(update_fields=["status", "updated_at"])
    return agent


def get_active_voice_agent(*, organisation, contact_centre) -> VoiceAgent | None:
    return (
        VoiceAgent.objects.select_related("active_version")
        .filter(
            organisation=organisation,
            contact_centre=contact_centre,
            status=VoiceAgent.Status.ACTIVE,
            active_version__isnull=False,
        )
        .first()
    )


# ---------------------------------------------------------------------------
# Session lifecycle
# ---------------------------------------------------------------------------


def _resolve_version_for_session(
    *,
    connection,
    voice_agent_version_id: str | None = None,
    voice_agent_id: str | None = None,
) -> VoiceAgentVersion:
    """Pick a draft or published version for initialize.

    Production SIP paths omit version ids and use the centre's active agent.
    Simulation / preview paths pass an explicit version (often draft).
    """

    if voice_agent_version_id:
        version = (
            VoiceAgentVersion.objects.select_related("voice_agent")
            .filter(
                id=voice_agent_version_id,
                voice_agent__organisation_id=connection.organisation_id,
            )
            .first()
        )
        if version is None:
            raise NotFoundError("Voice agent version not found.")
        if voice_agent_id and str(version.voice_agent_id) != str(voice_agent_id):
            raise ValidationError("Version does not belong to this voice agent.")
        return version

    agent = None
    if voice_agent_id:
        agent = (
            VoiceAgent.objects.select_related("active_version")
            .filter(
                id=voice_agent_id,
                organisation_id=connection.organisation_id,
            )
            .first()
        )
        if agent is None:
            raise NotFoundError("Voice agent not found.")
        if agent.active_version is not None:
            return agent.active_version
        draft = (
            agent.versions.exclude(status=VoiceAgentVersion.Status.ARCHIVED)
            .order_by("-version")
            .first()
        )
        if draft is None:
            raise ValidationError("Voice agent has no version to run.")
        return draft

    agent = get_active_voice_agent(
        organisation=connection.organisation,
        contact_centre=connection.contact_centre,
    )
    if agent is None or agent.active_version is None:
        raise ValidationError("No active voice agent for this contact centre.")
    return agent.active_version


@atomic_core
def initialize_voice_session(
    *,
    provider_connection_id: str,
    provider_call_id: str,
    room_name: str,
    language: str | None = None,
    voice_agent_version_id: str | None = None,
    voice_agent_id: str | None = None,
    simulation: bool = False,
) -> VoiceSession:
    """Create or reconcile the session for a provider call.

    Tenant context is resolved server-side from the provider connection; the
    caller cannot select an organisation.
    """

    connection = resolve_active_voice_connection(
        provider_connection_id=provider_connection_id
    )
    if connection is None:
        raise NotFoundError(
            "No active voice connection for this provider account.",
            provider_connection_id=provider_connection_id,
        )

    version = _resolve_version_for_session(
        connection=connection,
        voice_agent_version_id=voice_agent_version_id,
        voice_agent_id=voice_agent_id,
    )
    config = version.config
    parsed = _parse_config(config)

    interaction, _ = get_or_create_interaction(
        connection=connection,
        provider_call_id=provider_call_id,
        is_simulation=simulation,
        metadata=(
            {
                "simulation": True,
                "voice_agent_id": str(version.voice_agent_id),
                "voice_agent_version_id": str(version.id),
            }
            if simulation
            else None
        ),
        from_number="simulation" if simulation else None,
        to_number="simulation" if simulation else None,
    )
    if simulation and not interaction.is_simulation:
        interaction.is_simulation = True
        meta = dict(interaction.metadata or {})
        meta["simulation"] = True
        interaction.metadata = meta
        interaction.save(update_fields=["is_simulation", "metadata", "updated_at"])

    if simulation and interaction.queue_id is None:
        queue_id = parsed.default_queue_id
        queue = None
        if queue_id is not None:
            queue = Queue.objects.filter(
                id=queue_id,
                contact_centre_id=connection.contact_centre_id,
                is_active=True,
            ).first()
        if queue is None:
            queue = (
                Queue.objects.filter(
                    contact_centre_id=connection.contact_centre_id,
                    is_active=True,
                )
                .order_by("created_at")
                .first()
            )
        if queue is not None:
            interaction.queue = queue
            interaction.save(update_fields=["queue", "updated_at"])

    needs_verification = bool(set(parsed.tools) & VERIFICATION_REQUIRED_TOOLS)

    existing = (
        VoiceSession.objects.select_for_update(of=("self",))
        .select_related("organisation", "interaction", "voice_agent_version")
        .filter(interaction=interaction)
        .exclude(status__in=[VoiceSession.Status.ENDED, VoiceSession.Status.FAILED])
        .first()
    )
    if existing is not None:
        # Retain the original agent version for an in-flight call. An ingress
        # stub has no version until this worker attaches one.
        update_fields: list[str] = []
        if room_name and existing.room_name != room_name:
            existing.room_name = room_name
            update_fields.append("room_name")
        if existing.voice_agent_version_id is None:
            existing.voice_agent_version = version
            existing.language = language or parsed.language
            update_fields.extend(["voice_agent_version", "language"])
        if update_fields:
            update_fields.append("updated_at")
            existing.save(update_fields=update_fields)
        return existing

    session = VoiceSession.objects.create(
        organisation=connection.organisation,
        interaction=interaction,
        voice_agent_version=version,
        status=VoiceSession.Status.INITIALIZING,
        engine_provider="livekit",
        room_name=room_name,
        language=language or parsed.language,
        authentication_status=(
            VoiceSession.AuthenticationStatus.PENDING
            if needs_verification
            else VoiceSession.AuthenticationStatus.NOT_REQUIRED
        ),
        started_at=timezone.now(),
    )

    record_audit_event(
        organisation=connection.organisation,
        actor_type="system",
        action="voice_session.initialized",
        resource_type="voice_session",
        resource_id=str(session.id),
        metadata={
            "voice_agent_version_id": str(version.id),
            "simulation": simulation,
        },
    )
    return session


def allowed_tools_for_session(session: VoiceSession) -> list[str]:
    config = session.voice_agent_version.config or {}
    names = list(config.get("tools") or [])
    for name in config.get("integration_tools") or []:
        if name not in names:
            names.append(name)
    # Sub-agent transfer is available when sub_agents are configured.
    if config.get("sub_agents") and "transfer_to_subagent" not in names:
        names.append("transfer_to_subagent")
    return names


def _simulation_channel_connection(*, voice_agent: VoiceAgent) -> ChannelConnection:
    """Reuse an active voice channel, or create a sim-only connection."""

    existing = (
        ChannelConnection.objects.filter(
            organisation_id=voice_agent.organisation_id,
            contact_centre_id=voice_agent.contact_centre_id,
            channel=ChannelConnection.Channel.VOICE,
            status=ChannelConnection.Status.ACTIVE,
        )
        .order_by("created_at")
        .first()
    )
    if existing is not None:
        return existing

    account_id = f"sim-{voice_agent.contact_centre_id}"
    connection, _ = ChannelConnection.objects.get_or_create(
        provider="livekit",
        provider_account_id=account_id,
        inbound_number="simulation",
        defaults={
            "organisation_id": voice_agent.organisation_id,
            "contact_centre_id": voice_agent.contact_centre_id,
            "channel": ChannelConnection.Channel.VOICE,
            "credential_reference": "",
            "status": ChannelConnection.Status.ACTIVE,
        },
    )
    return connection


def resolve_version_for_simulation(
    *, voice_agent: VoiceAgent, version_id=None
) -> VoiceAgentVersion:
    if version_id is not None:
        version = voice_agent.versions.filter(id=version_id).first()
        if version is None:
            raise NotFoundError("Voice agent version not found.")
        return version
    if voice_agent.active_version_id:
        return voice_agent.active_version
    draft = (
        voice_agent.versions.exclude(status=VoiceAgentVersion.Status.ARCHIVED)
        .order_by("-version")
        .first()
    )
    if draft is None:
        raise ValidationError("Save a version before starting a simulation.")
    return draft


@dataclass(frozen=True)
class SimulationSessionStart:
    token: str
    room_name: str
    livekit_url: str
    voice_agent_version_id: uuid.UUID
    provider_call_id: str


@atomic_core
def _prepare_simulation(
    *, voice_agent_id, version_id=None
) -> tuple[VoiceAgentVersion, ChannelConnection]:
    voice_agent = VoiceAgent.objects.select_related("active_version").get(
        pk=voice_agent_id
    )
    version = resolve_version_for_simulation(
        voice_agent=voice_agent, version_id=version_id
    )
    _parse_config(version.config)
    connection = _simulation_channel_connection(voice_agent=voice_agent)
    return version, connection


async def start_simulation_session(
    *,
    voice_agent: VoiceAgent,
    version_id=None,
    actor_identity: str = "designer",
) -> SimulationSessionStart:
    """Dispatch the voice worker into a browser test room (Murya-style)."""

    control = get_livekit_control()
    if control is None:
        raise ValidationError(
            "LiveKit is not configured. Set LIVEKIT_URL, LIVEKIT_API_KEY, "
            "and LIVEKIT_API_SECRET."
        )

    version, connection = await _prepare_simulation(
        voice_agent_id=voice_agent.pk, version_id=version_id
    )
    call_id = f"sim-{uuid.uuid4()}"
    room_name = f"sim-{voice_agent.id}-{uuid.uuid4().hex[:8]}"
    agent_name = getattr(settings, "VOICE_AGENT_NAME", None) or "kora-voice-agent"

    metadata = {
        "organisation_id": str(voice_agent.organisation_id),
        "voice_agent_id": str(voice_agent.id),
        "voice_agent_version_id": str(version.id),
        "provider_connection_id": connection.provider_account_id,
        "provider_call_id": call_id,
        "room_name": room_name,
        "preview": True,
        "simulation": True,
        "direction": "interactive",
        "language": version.config.get("language") or "en-NG",
    }
    await control.create_agent_dispatch(
        room_name=room_name,
        agent_name=agent_name,
        metadata=metadata,
    )

    token = mint_room_token(
        room_name=room_name,
        identity=actor_identity[:64] or "designer",
        publish=True,
    )
    livekit_url = settings.LIVEKIT_PUBLIC_URL or settings.LIVEKIT_URL
    return SimulationSessionStart(
        token=token,
        room_name=room_name,
        livekit_url=livekit_url,
        voice_agent_version_id=version.id,
        provider_call_id=call_id,
    )


@atomic_core
def mark_authentication_verified(*, session: VoiceSession, customer) -> VoiceSession:
    assert_same_organisation(
        organisation=session.organisation,
        objects=[("customer", customer)],
    )
    locked = VoiceSession.objects.select_for_update().get(pk=session.pk)
    locked.authentication_status = VoiceSession.AuthenticationStatus.VERIFIED
    locked.verified_customer = customer
    locked.save(
        update_fields=[
            "authentication_status",
            "verified_customer",
            "updated_at",
        ]
    )
    if not locked.interaction.customer_verified:
        locked.interaction.customer_verified = True
        locked.interaction.save(update_fields=["customer_verified", "updated_at"])
    record_audit_event(
        organisation=session.organisation,
        actor_type="system",
        action="voice_session.identity_verified",
        resource_type="voice_session",
        resource_id=str(session.id),
        metadata={"customer_id": str(customer.id)},
    )
    return locked


@dataclass(frozen=True)
class IdentityVerificationResult:
    status: str
    customer: object | None
    reason: str
    attempts_remaining: int


async def verify_caller_identity(
    *, session: VoiceSession, factor: str, method: str = "factor"
) -> IdentityVerificationResult:
    """Run the caller-verification workflow for a session.

    The caller is verified only when a configured provider positively matches
    them to a customer record. Attempts are bounded; once the limit is reached
    the session is marked failed and no further attempts are accepted, so a
    caller cannot brute-force a factor.
    """

    settled, organisation, phone_number = await _open_verification(
        session_id=session.pk, method=method
    )
    if settled is not None:
        return settled
    outcome = await get_identity_provider().verify_caller(
        organisation=organisation,
        phone_number=phone_number,
        factor=factor,
    )
    return await _record_verification(
        session_id=session.pk, method=method, outcome=outcome
    )


def _lock_session(session_id) -> VoiceSession:
    return (
        VoiceSession.objects.select_for_update(of=("self",))
        .select_related("organisation", "interaction", "verified_customer")
        .get(pk=session_id)
    )


def _settled_verification(
    locked: VoiceSession, *, method: str
) -> IdentityVerificationResult | None:
    """Already verified, or out of attempts: no provider call is needed."""

    if locked.is_verified():
        return IdentityVerificationResult(
            status=IdentityVerificationAttempt.Status.VERIFIED,
            customer=locked.verified_customer,
            reason="already_verified",
            attempts_remaining=_remaining_attempts(locked),
        )
    max_attempts = max(int(settings.IDENTITY_VERIFICATION_MAX_ATTEMPTS), 1)
    attempts = IdentityVerificationAttempt.objects.filter(voice_session=locked).count()
    if attempts < max_attempts:
        return None
    locked.authentication_status = VoiceSession.AuthenticationStatus.FAILED
    locked.save(update_fields=["authentication_status", "updated_at"])
    IdentityVerificationAttempt.objects.create(
        organisation=locked.organisation,
        voice_session=locked,
        method=method,
        status=IdentityVerificationAttempt.Status.LOCKED_OUT,
        attempt_number=attempts + 1,
        failure_reason="attempt_limit_reached",
    )
    return IdentityVerificationResult(
        status=IdentityVerificationAttempt.Status.LOCKED_OUT,
        customer=None,
        reason="attempt_limit_reached",
        attempts_remaining=0,
    )


@atomic_core
def _open_verification(*, session_id, method: str):
    locked = _lock_session(session_id)
    settled = _settled_verification(locked, method=method)
    return settled, locked.organisation, locked.interaction.from_number


@atomic_core
def _record_verification(
    *, session_id, method: str, outcome
) -> IdentityVerificationResult:
    locked = _lock_session(session_id)
    settled = _settled_verification(locked, method=method)
    if settled is not None:
        return settled
    attempt_number = (
        IdentityVerificationAttempt.objects.filter(voice_session=locked).count() + 1
    )

    if outcome.verified and outcome.customer is not None:
        verified = mark_authentication_verified.sync(
            session=locked, customer=outcome.customer
        )
        IdentityVerificationAttempt.objects.create(
            organisation=locked.organisation,
            voice_session=locked,
            method=method,
            status=IdentityVerificationAttempt.Status.VERIFIED,
            attempt_number=attempt_number,
            customer=outcome.customer,
        )
        return IdentityVerificationResult(
            status=IdentityVerificationAttempt.Status.VERIFIED,
            customer=verified.verified_customer,
            reason="verified",
            attempts_remaining=_remaining_attempts(locked, attempt_number),
        )

    remaining = _remaining_attempts(locked, attempt_number)
    if remaining <= 0:
        locked.authentication_status = VoiceSession.AuthenticationStatus.FAILED
        locked.save(update_fields=["authentication_status", "updated_at"])
    IdentityVerificationAttempt.objects.create(
        organisation=locked.organisation,
        voice_session=locked,
        method=method,
        status=IdentityVerificationAttempt.Status.FAILED,
        attempt_number=attempt_number,
        failure_reason=outcome.reason or "verification_failed",
    )
    record_audit_event(
        organisation=locked.organisation,
        actor_type="system",
        action="voice_session.identity_verification_failed",
        resource_type="voice_session",
        resource_id=str(locked.id),
        metadata={"reason": outcome.reason, "attempt": attempt_number},
    )
    return IdentityVerificationResult(
        status=IdentityVerificationAttempt.Status.FAILED,
        customer=None,
        reason=outcome.reason or "verification_failed",
        attempts_remaining=remaining,
    )


def _remaining_attempts(session: VoiceSession, consumed: int | None = None) -> int:
    max_attempts = max(int(settings.IDENTITY_VERIFICATION_MAX_ATTEMPTS), 1)
    used = (
        consumed
        if consumed is not None
        else IdentityVerificationAttempt.objects.filter(voice_session=session).count()
    )
    return max(max_attempts - used, 0)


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
        from apps.interactions.services.artifacts import (
            persist_transcript_from_report,
        )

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

    agent_id = session.voice_agent_version.voice_agent_id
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

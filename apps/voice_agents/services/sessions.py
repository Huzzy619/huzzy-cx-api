"""Voice agent configuration lifecycle and session services."""

from __future__ import annotations

from dataclasses import dataclass

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.audit.models import record_audit_event
from apps.common.exceptions import (
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)
from apps.common.outbox import write_outbox_event
from apps.common.tenancy import assert_same_organisation
from apps.interactions.models import InteractionEvent
from apps.telephony.services.events import (
    get_or_create_interaction,
    resolve_active_voice_connection,
)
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


@transaction.atomic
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


@transaction.atomic
def create_voice_agent_version(
    *, voice_agent: VoiceAgent, config: dict
) -> VoiceAgentVersion:
    _parse_config(config)
    agent = VoiceAgent.objects.select_for_update().get(pk=voice_agent.pk)
    next_version = (
        agent.versions.order_by("-version")
        .values_list("version", flat=True)
        .first()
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


@transaction.atomic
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
    locked.save(
        update_fields=["status", "published_at", "published_by", "updated_at"]
    )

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


@transaction.atomic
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


@transaction.atomic
def initialize_voice_session(
    *,
    provider_connection_id: str,
    provider_call_id: str,
    room_name: str,
    language: str | None = None,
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

    agent = get_active_voice_agent(
        organisation=connection.organisation,
        contact_centre=connection.contact_centre,
    )
    if agent is None or agent.active_version is None:
        raise ValidationError("No active voice agent for this contact centre.")

    config = agent.active_version.config
    parsed = _parse_config(config)

    interaction, _ = get_or_create_interaction(
        connection=connection,
        provider_call_id=provider_call_id,
    )

    needs_verification = bool(
        set(parsed.tools) & VERIFICATION_REQUIRED_TOOLS
    )

    existing = (
        VoiceSession.objects.select_for_update()
        .filter(interaction=interaction)
        .exclude(
            status__in=[VoiceSession.Status.ENDED, VoiceSession.Status.FAILED]
        )
        .first()
    )
    if existing is not None:
        # Retain the original agent version for an in-flight call.
        if room_name and existing.room_name != room_name:
            existing.room_name = room_name
            existing.save(update_fields=["room_name", "updated_at"])
        return existing

    session = VoiceSession.objects.create(
        organisation=connection.organisation,
        interaction=interaction,
        voice_agent_version=agent.active_version,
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
        metadata={"voice_agent_version_id": str(agent.active_version_id)},
    )
    return session


def allowed_tools_for_session(session: VoiceSession) -> list[str]:
    config = session.voice_agent_version.config
    return list(config.get("tools", []))


@transaction.atomic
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


@transaction.atomic
def verify_caller_identity(
    *, session: VoiceSession, factor: str, method: str = "factor"
) -> IdentityVerificationResult:
    """Run the caller-verification workflow for a session.

    The caller is verified only when a configured provider positively matches
    them to a customer record. Attempts are bounded; once the limit is reached
    the session is marked failed and no further attempts are accepted, so a
    caller cannot brute-force a factor.
    """

    locked = VoiceSession.objects.select_for_update().get(pk=session.pk)
    if locked.is_verified():
        return IdentityVerificationResult(
            status=IdentityVerificationAttempt.Status.VERIFIED,
            customer=locked.verified_customer,
            reason="already_verified",
            attempts_remaining=_remaining_attempts(locked),
        )

    max_attempts = max(int(settings.IDENTITY_VERIFICATION_MAX_ATTEMPTS), 1)
    attempts = IdentityVerificationAttempt.objects.filter(
        voice_session=locked
    ).count()
    attempt_number = attempts + 1

    if attempts >= max_attempts:
        locked.authentication_status = VoiceSession.AuthenticationStatus.FAILED
        locked.save(update_fields=["authentication_status", "updated_at"])
        IdentityVerificationAttempt.objects.create(
            organisation=locked.organisation,
            voice_session=locked,
            method=method,
            status=IdentityVerificationAttempt.Status.LOCKED_OUT,
            attempt_number=attempt_number,
            failure_reason="attempt_limit_reached",
        )
        return IdentityVerificationResult(
            status=IdentityVerificationAttempt.Status.LOCKED_OUT,
            customer=None,
            reason="attempt_limit_reached",
            attempts_remaining=0,
        )

    provider = get_identity_provider()
    outcome = provider.verify_caller(
        organisation=locked.organisation,
        phone_number=locked.interaction.from_number,
        factor=factor,
    )

    if outcome.verified and outcome.customer is not None:
        verified = mark_authentication_verified(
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
        else IdentityVerificationAttempt.objects.filter(
            voice_session=session
        ).count()
    )
    return max(max_attempts - used, 0)


def record_voice_session_event(
    *,
    session: VoiceSession,
    event_type: str,
    source_event_id: str,
    occurred_at=None,
    payload: dict | None = None,
) -> InteractionEvent:
    try:
        event, _ = InteractionEvent.objects.get_or_create(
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
        return event
    except IntegrityError:
        return InteractionEvent.objects.get(
            source=InteractionEvent.Source.VOICE_AGENT,
            source_scope=str(session.id),
            source_event_id=source_event_id,
        )


@transaction.atomic
def end_voice_session(
    *, session: VoiceSession, reason: str = ""
) -> VoiceSession:
    locked = VoiceSession.objects.select_for_update().get(pk=session.pk)
    if locked.status == VoiceSession.Status.ENDED:
        return locked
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
    return locked


def issue_session_worker_credential(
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

    session = (
        VoiceSession.objects.select_related("voice_agent_version")
        .filter(id=session_id)
        .first()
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

"""Caller identity verification for voice sessions."""

from dataclasses import dataclass

from django.conf import settings

from apps.audit.models import record_audit_event
from apps.common.db import atomic_core
from apps.common.tenancy import assert_same_organisation
from apps.voice_agents.models import (
    IdentityVerificationAttempt,
    VoiceSession,
)
from apps.voice_agents.providers import get_identity_provider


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

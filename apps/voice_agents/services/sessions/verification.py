"""Caller identity verification for voice sessions."""

from dataclasses import dataclass

from django.conf import settings

from apps.audit.models import record_audit_event
from apps.common.db import atomic_core
from apps.common.tenancy import assert_same_organisation
from apps.customers.models import Customer
from apps.voice_agents.models import (
    IdentityVerificationAttempt,
    VoiceSession,
)
from apps.voice_agents.providers import VERIFICATION_UNAVAILABLE
from apps.voice_agents.services.sessions.identity_methods import (
    CODE_EXPIRED,
    CODE_SENT,
    CUSTOMER_NOT_FOUND,
    NUMBER_NEEDED,
    TOO_MANY,
    check_identity,
)

NOT_RECOGNISED = "not_recognised"
UNAVAILABLE = "unavailable"

# Failure reasons where no code was checked, and the status each one reports.
# These tries are recorded but do not count towards the attempt limit: a guessed
# code could not have unlocked anything.
UNCHECKED_STATUSES = {
    CUSTOMER_NOT_FOUND: NOT_RECOGNISED,
    VERIFICATION_UNAVAILABLE: UNAVAILABLE,
    CODE_EXPIRED: CODE_EXPIRED,
    TOO_MANY: "locked_out",
}

# Steps on the way to a check. Nothing was tried yet, so nothing is recorded.
FIRST_STEPS = frozenset({CODE_SENT, NUMBER_NEEDED})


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

    _link_verified_customer(locked.interaction, customer)

    record_audit_event(
        organisation=session.organisation,
        actor_type="system",
        action="voice_session.identity_verified",
        resource_type="voice_session",
        resource_id=str(session.id),
        metadata={"customer_id": str(customer.id)},
    )

    return locked


def _link_verified_customer(interaction, customer) -> None:
    """Mark the interaction verified and attach the customer if none is set yet."""

    changed = []

    if not interaction.customer_verified:
        interaction.customer_verified = True
        changed.append("customer_verified")

    if interaction.customer_id is None:
        interaction.customer = customer
        changed.append("customer")

    if changed:
        interaction.save(update_fields=[*changed, "updated_at"])


@dataclass(frozen=True)
class IdentityVerificationResult:
    status: str
    customer: Customer | None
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

    settled, locked, attempts_remaining = await _open_verification(
        session_id=session.pk, method=method
    )
    if settled is not None:
        return settled

    outcome = await check_identity(
        method=locked.identity_method,
        interaction=locked.interaction,
        organisation=locked.organisation,
        factor=factor,
    )
    if outcome.reason in FIRST_STEPS:
        return IdentityVerificationResult(
            status=outcome.reason,
            customer=None,
            reason=outcome.reason,
            attempts_remaining=attempts_remaining,
        )

    return await _record_verification(
        session_id=session.pk, method=method, outcome=outcome
    )


def _lock_session(session_id) -> VoiceSession:
    return (
        VoiceSession.objects.select_for_update(of=("self",))
        .select_related(
            "organisation", "interaction__organisation", "verified_customer"
        )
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
    attempts = _counted_attempts(locked)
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
    return settled, locked, _remaining_attempts(locked)


@atomic_core
def _record_verification(
    *, session_id, method: str, outcome
) -> IdentityVerificationResult:
    """Save the result of an identity check and work out the tries left.

    The session is locked, so two checks at once cannot both use the last try. When
    the check could not be made at all, the caller does not lose a try.
    """

    locked = _lock_session(session_id)
    settled = _settled_verification(locked, method=method)
    if settled is not None:
        return settled

    attempt_number = (
        IdentityVerificationAttempt.objects.filter(voice_session=locked).count() + 1
    )

    if outcome.reason in UNCHECKED_STATUSES:
        return _record_unchecked_try(locked, method, attempt_number, outcome.reason)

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
            attempts_remaining=_remaining_attempts(locked, consumed_now=1),
        )

    remaining = _remaining_attempts(locked, consumed_now=1)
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


def _record_unchecked_try(
    locked: VoiceSession, method: str, attempt_number: int, reason: str
) -> IdentityVerificationResult:
    IdentityVerificationAttempt.objects.create(
        organisation=locked.organisation,
        voice_session=locked,
        method=method,
        status=IdentityVerificationAttempt.Status.FAILED,
        attempt_number=attempt_number,
        failure_reason=reason,
    )

    record_audit_event(
        organisation=locked.organisation,
        actor_type="system",
        action="voice_session.identity_verification_failed",
        resource_type="voice_session",
        resource_id=str(locked.id),
        metadata={"reason": reason, "attempt": attempt_number},
    )

    return IdentityVerificationResult(
        status=UNCHECKED_STATUSES[reason],
        customer=None,
        reason=reason,
        attempts_remaining=_remaining_attempts(locked),
    )


def _counted_attempts(session: VoiceSession) -> int:
    """Attempts that count towards the limit: every try where a code was checked."""

    return (
        IdentityVerificationAttempt.objects.filter(voice_session=session)
        .exclude(failure_reason__in=UNCHECKED_STATUSES)
        .count()
    )


def _remaining_attempts(session: VoiceSession, consumed_now: int = 0) -> int:
    """Attempts left, counting ``consumed_now`` tries not yet saved."""

    max_attempts = max(int(settings.IDENTITY_VERIFICATION_MAX_ATTEMPTS), 1)
    used = _counted_attempts(session) + consumed_now
    return max(max_attempts - used, 0)

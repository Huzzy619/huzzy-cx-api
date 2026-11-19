"""OTP challenges that set Interaction.customer_verified."""

import hashlib
import hmac
import secrets
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from apps.common.db import atomic_core
from apps.common.exceptions import NotFoundError, ValidationError
from apps.common.outbox import write_outbox_event
from apps.interactions.models import Interaction, VerificationChallenge
from apps.voice_agents.models import VoiceSession

_TTL = timedelta(minutes=5)


def _max_attempts() -> int:
    return int(getattr(settings, "IDENTITY_VERIFICATION_MAX_ATTEMPTS", 3) or 3)


async def send_challenge(*, organisation_id, interaction_id) -> VerificationChallenge:
    interaction = await _interaction(organisation_id, interaction_id)
    return await _open_challenge(interaction=interaction, code=_issue_code())


@atomic_core
def _open_challenge(*, interaction: Interaction, code: str) -> VerificationChallenge:
    VerificationChallenge.objects.filter(
        interaction=interaction,
        status=VerificationChallenge.Status.PENDING,
    ).update(status=VerificationChallenge.Status.EXPIRED)
    return VerificationChallenge.objects.create(
        organisation_id=interaction.organisation_id,
        interaction=interaction,
        code_hash=_hash(code),
        expires_at=timezone.now() + _TTL,
        status=VerificationChallenge.Status.PENDING,
    )


async def check_challenge(*, organisation_id, interaction_id, code: str) -> dict:
    interaction = await _interaction(organisation_id, interaction_id)
    result = await _check(interaction=interaction, code_hash=_hash(code))
    if isinstance(result, ValidationError):
        raise result
    return result


@atomic_core
def _check(*, interaction: Interaction, code_hash: str) -> dict | ValidationError:
    """Returns the refusal instead of raising so the expiry write commits."""

    challenge = (
        VerificationChallenge.objects.select_for_update()
        .filter(
            interaction=interaction,
            status=VerificationChallenge.Status.PENDING,
        )
        .order_by("-created_at")
        .first()
    )
    if challenge is None:
        return ValidationError("No verification challenge is pending.")
    if challenge.expires_at <= timezone.now():
        challenge.status = VerificationChallenge.Status.EXPIRED
        challenge.save(update_fields=["status", "updated_at"])
        return ValidationError("Verification challenge has expired.")
    if not hmac.compare_digest(challenge.code_hash, code_hash):
        challenge.attempts += 1
        if challenge.attempts >= _max_attempts():
            challenge.status = VerificationChallenge.Status.FAILED
        challenge.save(update_fields=["attempts", "status", "updated_at"])
        return {
            "challenge_id": challenge.id,
            "status": challenge.status,
            "customer_verified": False,
        }
    challenge.status = VerificationChallenge.Status.VERIFIED
    challenge.save(update_fields=["status", "updated_at"])
    _mark_verified(interaction)
    return {
        "challenge_id": challenge.id,
        "status": VerificationChallenge.Status.VERIFIED,
        "customer_verified": True,
    }


def _mark_verified(interaction: Interaction) -> None:
    if not interaction.customer_verified:
        interaction.customer_verified = True
        interaction.save(update_fields=["customer_verified", "updated_at"])
    session = (
        VoiceSession.objects.filter(interaction=interaction)
        .order_by("-created_at")
        .first()
    )
    if (
        session is not None
        and session.authentication_status != VoiceSession.AuthenticationStatus.VERIFIED
    ):
        session.authentication_status = VoiceSession.AuthenticationStatus.VERIFIED
        update_fields = ["authentication_status", "updated_at"]
        if interaction.customer_id and session.verified_customer_id is None:
            session.verified_customer_id = interaction.customer_id
            update_fields.append("verified_customer")
        session.save(update_fields=update_fields)
    write_outbox_event(
        organisation=interaction.organisation,
        aggregate_type="interaction",
        aggregate_id=interaction.id,
        event_type="interaction.customer_verified",
        payload={"interaction_id": str(interaction.id)},
    )


async def _interaction(organisation_id, interaction_id) -> Interaction:
    query = Interaction.objects.select_related("organisation").filter(pk=interaction_id)
    if organisation_id is not None:
        query = query.filter(organisation_id=organisation_id)
    interaction = await query.afirst()
    if interaction is None:
        raise NotFoundError("Interaction not found.")
    return interaction


def _issue_code() -> str:
    configured = getattr(settings, "IDENTITY_VERIFICATION_DEMO_CODE", "") or ""
    if configured:
        return str(configured)
    return f"{secrets.randbelow(1_000_000):06d}"


def _hash(code: str) -> str:
    return hmac.new(
        settings.SECRET_KEY.encode("utf-8"),
        code.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()

"""OTP challenges that set Interaction.customer_verified."""

import hashlib
import hmac
import secrets
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from apps.common.db import atomic_core, release_db_connection
from apps.common.exceptions import NotFoundError, ValidationError
from apps.common.outbox import write_outbox_event
from apps.interactions.models import Interaction, VerificationChallenge
from apps.voice_agents.models import VoiceSession

_TTL = timedelta(minutes=5)

# Test conversations never text a real person.
TEST_CODE = "123456"


def _max_attempts() -> int:
    return int(getattr(settings, "IDENTITY_VERIFICATION_MAX_ATTEMPTS", 3) or 3)


async def send_challenge(*, organisation_id, interaction_id) -> VerificationChallenge:
    """Text the customer a code, if the business checks identity that way."""

    from apps.connections.services.recognition import customer_number, recognise
    from apps.customers.models import IdentityCheck
    from apps.customers.services.identity_check import identity_method

    interaction = await _interaction(organisation_id, interaction_id)
    method = await identity_method(interaction.organisation_id)
    if method != IdentityCheck.Method.CODE:
        raise ValidationError("This organisation does not check identity with a code.")

    number = customer_number(interaction)
    if (await recognise(interaction.organisation_id, number)).customer is None:
        raise ValidationError("This number is not linked to one customer.")

    return await text_code(interaction=interaction, number=number)


async def text_code(*, interaction: Interaction, number: str) -> VerificationChallenge:
    """Save a new code and text it. Raises when the text can't be sent."""

    code = TEST_CODE if interaction.is_simulation else _issue_code()
    challenge = await _open_challenge(interaction=interaction, code=code)

    if interaction.is_simulation:
        return challenge

    from apps.notifications.messaging.sms.factory import SMSProviderFactory

    name = interaction.organisation.name
    await release_db_connection()

    try:
        await SMSProviderFactory.get_sms_provider().send_sms_async(
            to=number,
            text=(
                f"{code} is your {name} code. It works for 5 minutes. "
                "Only share it in the conversation you are having now."
            ),
        )
    except Exception:
        challenge.status = VerificationChallenge.Status.FAILED
        await challenge.asave(update_fields=["status", "updated_at"])
        raise

    return challenge


async def code_matches(*, interaction: Interaction, code: str) -> bool | None:
    """Whether this is the code. None when no code is waiting."""

    result = await _compare(interaction=interaction, code_hash=_hash(code))
    if isinstance(result, ValidationError):
        return None

    return result.status == VerificationChallenge.Status.VERIFIED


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
    challenge = _compare.sync(interaction=interaction, code_hash=code_hash)
    if isinstance(challenge, ValidationError):
        return challenge

    verified = challenge.status == VerificationChallenge.Status.VERIFIED
    if verified:
        _mark_verified(interaction)

    return {
        "challenge_id": challenge.id,
        "status": challenge.status,
        "customer_verified": verified,
    }


@atomic_core
def _compare(
    *, interaction: Interaction, code_hash: str
) -> VerificationChallenge | ValidationError:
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
        return challenge

    challenge.status = VerificationChallenge.Status.VERIFIED
    challenge.save(update_fields=["status", "updated_at"])

    return challenge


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

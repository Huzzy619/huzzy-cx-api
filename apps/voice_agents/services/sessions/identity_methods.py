"""Checking who a customer is, the way their business chose (IdentityCheck)."""

import logging
import re

from apps.audit.models import arecord_audit_event
from apps.common.db import atomic_core
from apps.common.exceptions import RateLimitedError
from apps.connections.services.recognition import (
    customer_number,
    find,
    find_now,
    recognise,
    recognise_now,
)
from apps.customers.models import Customer, IdentityCheck
from apps.customers.services.identity_check import identity_method_now, identity_section
from apps.identity.services.sign_in.throttle import hit
from apps.integrations.services.security.caller_codes import (
    TEST_CODE,
    code_matches,
    text_code,
)
from apps.interactions.models import Interaction
from apps.voice_agents.models import VoiceSession
from apps.voice_agents.providers import (
    VERIFICATION_UNAVAILABLE,
    VerificationOutcome,
    get_identity_provider,
    hmac_compare,
)

logger = logging.getLogger(__name__)

Method = IdentityCheck.Method

CUSTOMER_NOT_FOUND = "customer_not_found"
CODE_SENT = "code_sent"
NUMBER_NEEDED = "number_needed"
CODE_EXPIRED = "code_expired"
TOO_MANY = "too_many_checks"

VERIFY_TOOL = "verify_caller_identity"

# How many keypad digits to wait for. "#" always finishes early.
_KEYPAD_DIGITS = {Method.CODE: 6, Method.REFERENCE: 20, "": 4}

_DAY = 24 * 60 * 60
_HOUR = 60 * 60


async def apply_identity_choice(session: VoiceSession) -> VoiceSession:
    """Fix how this conversation checks identity, the first time it starts."""

    if not session.identity_method:
        chosen = await _apply(session_id=session.pk)
        for name in _DECIDED:
            setattr(session, name, getattr(chosen, name))
    return session


_DECIDED = ("identity_method", "authentication_status", "verified_customer_id")


@atomic_core
def _apply(*, session_id) -> VoiceSession:
    session = (
        VoiceSession.objects.select_for_update(of=("self",))
        .select_related("interaction")
        .get(pk=session_id)
    )
    if not session.identity_method:
        apply_identity_choice_now(session, session.interaction)

    return session


def apply_identity_choice_now(session: VoiceSession, interaction: Interaction) -> None:
    """The same, for code already inside a transaction.

    A business that goes by the number knows its customer from the start.
    """

    session.identity_method = identity_method_now(session.organisation_id)
    session.save(update_fields=["identity_method", "updated_at"])

    if session.identity_method != Method.PHONE or session.verified_customer_id:
        return

    look = find_now if interaction.is_simulation else recognise_now
    customer = look(session.organisation_id, customer_number(interaction)).customer
    if customer is None:
        return

    # The stubs type a nullable foreign key as always empty.
    session.verified_customer = customer  # pyright: ignore[reportAttributeAccessIssue]
    session.authentication_status = VoiceSession.AuthenticationStatus.BY_NUMBER
    session.save(
        update_fields=["verified_customer", "authentication_status", "updated_at"]
    )

    if interaction.customer_id is None:
        interaction.customer = customer  # pyright: ignore[reportAttributeAccessIssue]
        interaction.save(update_fields=["customer", "updated_at"])


def never_asks(method: str) -> bool:
    # Blank: the session started before businesses could choose.
    return bool(method) and method not in IdentityCheck.ASKS


def keypad_digits(method: str, tools: list[str]) -> int:
    """0 when the keypad is not used to check identity."""

    return _KEYPAD_DIGITS.get(method, 0) if VERIFY_TOOL in tools else 0


async def rules_for(session: VoiceSession, config: dict) -> str:
    """What this conversation's agent is told about checking identity."""

    if not session.identity_method:
        return ""

    customer = None

    if session.knows_customer():
        customer = await Customer.objects.aget(pk=session.verified_customer_id)

    return identity_section(
        session.identity_method,
        can_check=VERIFY_TOOL in (config.get("tools") or []),
        known=customer is not None,
        name=customer.display_name if customer else "",
    )


async def try_out(*, method: str, organisation, number: str, factor: str):
    """The same check in a written test, which has no conversation to text."""

    if method not in IdentityCheck.ASKS:
        return await get_identity_provider().verify_caller(
            organisation=organisation, phone_number=number, factor=factor
        )

    customer = (await find(organisation.pk, number)).customer
    if customer is None or (
        method == Method.REFERENCE and not _plain(customer.external_reference)
    ):
        return _not_yet(CUSTOMER_NOT_FOUND)

    if not factor.strip():
        return _not_yet(CODE_SENT if method == Method.CODE else NUMBER_NEEDED)

    right = TEST_CODE if method == Method.CODE else customer.external_reference
    if not hmac_compare(_plain(factor), _plain(right)):
        return _not_yet("factor_mismatch")

    return VerificationOutcome(verified=True, customer=customer, reason="verified")


async def check_identity(
    *, method: str, interaction: Interaction, organisation, factor: str
) -> VerificationOutcome:
    """One step of the check. Without a ``factor``, a code is sent or asked for."""

    number = customer_number(interaction)

    if method not in IdentityCheck.ASKS:
        # Sessions started before businesses could choose.
        return await get_identity_provider().verify_caller(
            organisation=organisation, phone_number=number, factor=factor
        )

    look = find if interaction.is_simulation else recognise
    customer = (await look(organisation.pk, number)).customer
    if customer is None or (
        method == Method.REFERENCE and not _plain(customer.external_reference)
    ):
        return _not_yet(CUSTOMER_NOT_FOUND)

    if not factor.strip():
        if method == Method.REFERENCE:
            return _not_yet(NUMBER_NEEDED)
        return _not_yet(await _send_code(interaction, number))

    try:
        # Across conversations: calling back is not a way to keep guessing.
        await hit(f"identity-check:{customer.pk}", limit=15, window=_DAY)
    except RateLimitedError:
        return _not_yet(TOO_MANY)

    if method == Method.REFERENCE:
        right = hmac_compare(_plain(factor), _plain(customer.external_reference))
    else:
        found = await code_matches(interaction=interaction, code=_plain(factor))
        if found is None:
            return _not_yet(CODE_EXPIRED)

        right = found

    if not right:
        return VerificationOutcome(verified=False, reason="factor_mismatch")

    return VerificationOutcome(verified=True, customer=customer, reason="verified")


async def _send_code(interaction: Interaction, number: str) -> str:
    try:
        await hit(
            f"identity-code:{interaction.organisation_id}:{number}",
            limit=5,
            window=_HOUR,
        )
    except RateLimitedError:
        return TOO_MANY

    try:
        await text_code(interaction=interaction, number=number)
    except Exception:  # noqa: BLE001 - any failed text means there is no code
        logger.exception("Could not text an identity code")
        return VERIFICATION_UNAVAILABLE

    await arecord_audit_event(
        organisation=interaction.organisation,
        actor_type="system",
        action="voice_session.identity_code_sent",
        resource_type="interaction",
        resource_id=str(interaction.pk),
    )

    return CODE_SENT


def _not_yet(reason: str) -> VerificationOutcome:
    return VerificationOutcome(verified=False, reason=reason)


def _plain(value: str) -> str:
    """ "AC 12-34" and "ac1234" are the same number said differently."""

    return re.sub(r"[\W_]", "", value or "").lower()

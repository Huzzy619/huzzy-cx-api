"""Provider-neutral adapters for voicebot business data.

The model must never infer business facts. These providers are the only way a
tool obtains authoritative transaction or knowledge data, and the default
implementations deliberately return an explicit ``unknown``/empty result until
a customer integration is configured.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol

from django.conf import settings

TransactionState = Literal[
    "pending", "successful", "failed", "reversed", "unknown"
]


@dataclass(frozen=True)
class TransactionStatus:
    reference: str
    status: TransactionState
    customer_message: str
    amount_display: str | None = None
    currency: str | None = None


@dataclass(frozen=True)
class KnowledgeMatch:
    document_id: str
    title: str
    snippet: str


class TransactionStatusProvider(Protocol):
    def get_status(
        self, *, organisation, customer, reference: str
    ) -> TransactionStatus: ...


class KnowledgeProvider(Protocol):
    def search(
        self, *, organisation, query: str, limit: int = 3
    ) -> list[KnowledgeMatch]: ...


@dataclass(frozen=True)
class VerificationOutcome:
    """Result of an identity-verification attempt.

    ``customer`` is only set when the caller has been positively matched to a
    customer record. A failure is explicit: the platform never treats an
    absent result as a pass.
    """

    verified: bool
    customer: object | None = None
    reason: str = ""


class IdentityVerificationProvider(Protocol):
    def verify_caller(
        self, *, organisation, phone_number: str, factor: str
    ) -> VerificationOutcome: ...


class UnavailableTransactionProvider:
    """Default provider used until a fintech integration is configured."""

    def get_status(
        self, *, organisation, customer, reference: str
    ) -> TransactionStatus:
        return TransactionStatus(
            reference=reference,
            status="unknown",
            customer_message=(
                "I couldn't retrieve that transaction right now. "
                "I can pass you to a colleague who can check it."
            ),
        )


class EmptyKnowledgeProvider:
    """Default provider returning no approved content."""

    def search(
        self, *, organisation, query: str, limit: int = 3
    ) -> list[KnowledgeMatch]:
        return []


def _normalise_phone(value: str) -> str:
    digits = "".join(ch for ch in (value or "") if ch.isdigit() or ch == "+")
    if digits and not digits.startswith("+"):
        digits = f"+{digits}"
    return digits


class UnavailableVerificationProvider:
    """Fails closed until a fintech verification integration is configured.

    A caller is never treated as verified by default: if we cannot positively
    prove ownership of the customer record, the session stays unverified and
    verification-gated tools remain denied.
    """

    def verify_caller(
        self, *, organisation, phone_number: str, factor: str
    ) -> VerificationOutcome:
        return VerificationOutcome(
            verified=False, reason="verification_unavailable"
        )


class DemoVerificationProvider:
    """Deterministic verification for development and tests.

    The caller must first resolve to a known customer by phone; a configured
    per-deployment factor then proves ownership. This is disabled in production
    (an empty code selects :class:`UnavailableVerificationProvider`).
    """

    def __init__(self, *, expected_factor: str) -> None:
        self._expected_factor = expected_factor

    def verify_caller(
        self, *, organisation, phone_number: str, factor: str
    ) -> VerificationOutcome:
        from apps.customers.models import CustomerIdentifier

        identifier = (
            CustomerIdentifier.objects.select_related("customer")
            .filter(
                organisation=organisation,
                identifier_type=CustomerIdentifier.Type.PHONE,
                normalized_value=_normalise_phone(phone_number),
            )
            .first()
        )
        if identifier is None:
            return VerificationOutcome(
                verified=False, reason="customer_not_found"
            )
        if not factor or not hmac_compare(factor, self._expected_factor):
            return VerificationOutcome(
                verified=False, reason="factor_mismatch"
            )
        return VerificationOutcome(
            verified=True, customer=identifier.customer, reason="verified"
        )


def hmac_compare(left: str, right: str) -> bool:
    import hmac

    return hmac.compare_digest(left.encode(), right.encode())


def get_transaction_provider() -> TransactionStatusProvider:
    provider = settings.AI_PROVIDER  # replaced by the configured integration
    if provider == "stub":
        return UnavailableTransactionProvider()
    return get_configured_transaction_provider()


def get_configured_transaction_provider() -> TransactionStatusProvider:
    """Return the configured fintech transaction adapter.

    Falls back to the explicit ``unknown`` provider so the voicebot never
    invents a transaction outcome when no integration is configured.
    """

    from apps.integrations.fintech import build_transaction_provider

    return build_transaction_provider()


def get_knowledge_provider() -> KnowledgeProvider:
    from apps.integrations.knowledge import build_knowledge_provider

    return build_knowledge_provider()


def get_identity_provider() -> IdentityVerificationProvider:
    demo_code = getattr(settings, "IDENTITY_VERIFICATION_DEMO_CODE", "") or ""
    if demo_code:
        return DemoVerificationProvider(expected_factor=demo_code)
    return UnavailableVerificationProvider()

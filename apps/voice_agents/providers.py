"""Provider-neutral adapters for voicebot business data.

The model must never infer business facts. These providers are the only way a
tool obtains authoritative knowledge data, and the default implementation
deliberately returns an empty result until a customer integration is
configured.
"""

from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from django.conf import settings

from apps.common.phone import normalise_phone

if TYPE_CHECKING:
    from apps.customers.models import Customer


@dataclass(frozen=True)
class KnowledgeMatch:
    document_id: str
    title: str
    snippet: str
    source_id: str | None = None


class KnowledgeProvider(Protocol):
    async def search(
        self,
        *,
        organisation,
        query: str,
        limit: int = 3,
        source_ids: list | None = None,
    ) -> list[KnowledgeMatch]: ...


@dataclass(frozen=True)
class VerificationOutcome:
    """Result of an identity-verification attempt.

    ``customer`` is only set when the caller has been positively matched to a
    customer record. A failure is explicit: the platform never treats an
    absent result as a pass.
    """

    verified: bool
    customer: Customer | None = None
    reason: str = ""


class IdentityVerificationProvider(Protocol):
    async def verify_caller(
        self, *, organisation, phone_number: str, factor: str
    ) -> VerificationOutcome: ...


class EmptyKnowledgeProvider:
    """Default provider returning no approved content."""

    async def search(
        self,
        *,
        organisation,
        query: str,
        limit: int = 3,
        source_ids: list | None = None,
    ) -> list[KnowledgeMatch]:
        return []


# The provider could not check the code at all, so the caller did nothing wrong.
VERIFICATION_UNAVAILABLE = "verification_unavailable"


class UnavailableVerificationProvider:
    """Fails closed until a fintech verification integration is configured.

    A caller is never treated as verified by default: if we cannot positively
    prove ownership of the customer record, the session stays unverified and
    verification-gated tools remain denied.
    """

    async def verify_caller(
        self, *, organisation, phone_number: str, factor: str
    ) -> VerificationOutcome:
        return VerificationOutcome(verified=False, reason=VERIFICATION_UNAVAILABLE)


class DemoVerificationProvider:
    """Deterministic verification for development and tests.

    The caller must first resolve to a known customer by phone; a configured
    per-deployment factor then proves ownership. This is disabled in production
    (an empty code selects :class:`UnavailableVerificationProvider`).
    """

    def __init__(self, *, expected_factor: str) -> None:
        self._expected_factor = expected_factor

    async def verify_caller(
        self, *, organisation, phone_number: str, factor: str
    ) -> VerificationOutcome:
        from apps.customers.models import CustomerIdentifier

        identifier = await (
            CustomerIdentifier.objects.select_related("customer")
            .filter(
                organisation=organisation,
                identifier_type=CustomerIdentifier.Type.PHONE,
                normalized_value=normalise_phone(phone_number),
            )
            .afirst()
        )
        if identifier is None:
            return VerificationOutcome(verified=False, reason="customer_not_found")
        if not factor or not hmac_compare(factor, self._expected_factor):
            return VerificationOutcome(verified=False, reason="factor_mismatch")

        return VerificationOutcome(
            verified=True, customer=identifier.customer, reason="verified"
        )


def hmac_compare(left: str, right: str) -> bool:
    import hmac

    return hmac.compare_digest(left.encode(), right.encode())


def get_knowledge_provider() -> KnowledgeProvider:
    from apps.integrations.knowledge import build_knowledge_provider

    return build_knowledge_provider()


def get_identity_provider() -> IdentityVerificationProvider:
    demo_code = getattr(settings, "IDENTITY_VERIFICATION_DEMO_CODE", "") or ""
    if demo_code:
        return DemoVerificationProvider(expected_factor=demo_code)

    return UnavailableVerificationProvider()

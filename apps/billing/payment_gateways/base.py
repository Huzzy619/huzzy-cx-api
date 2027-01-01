"""Switchable payment gateway protocol (Teeket-shaped)."""

from dataclasses import dataclass
from typing import Any, Protocol


@dataclass(frozen=True)
class CheckoutSession:
    reference: str
    authorization_url: str
    access_code: str = ""
    raw: dict[str, Any] | None = None


@dataclass(frozen=True)
class VerifiedTransaction:
    reference: str
    status: str
    amount_cents: int
    currency: str = ""
    raw: dict[str, Any] | None = None

    @property
    def succeeded(self) -> bool:
        return self.status.lower() == "success"


class PaymentGatewayNotConfiguredError(RuntimeError):
    """The selected gateway has no credentials on this deployment."""


class PaymentGatewayError(RuntimeError):
    """A gateway call failed. ``body`` is the provider's reply, when there is one."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        body: Any = None,
    ):
        super().__init__(message)
        self.status_code = status_code
        self.body = body

    @property
    def provider_message(self) -> str:
        message = self.body.get("message") if isinstance(self.body, dict) else ""
        return str(message or "")

    @property
    def is_duplicate_reference(self) -> bool:
        """True when the provider already has a checkout for this reference."""

        return False


class PaymentGateway(Protocol):
    name: str
    # Path (under PUBLIC_API_BASE_URL) the provider redirects the payer back to.
    callback_path: str

    def is_configured(self) -> bool: ...

    async def initialize_checkout(
        self,
        *,
        email: str,
        amount_cents: int,
        reference: str,
        currency: str = "NGN",
        callback_url: str = "",
        metadata: dict[str, Any] | None = None,
    ) -> CheckoutSession: ...

    async def verify_transaction(self, reference: str) -> VerifiedTransaction: ...

    def verify_webhook_signature(
        self, *, body: bytes, signature_header: str
    ) -> bool: ...

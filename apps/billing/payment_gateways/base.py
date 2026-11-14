"""Switchable payment gateway protocol (Teeket-shaped)."""

from __future__ import annotations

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


class PaymentGateway(Protocol):
    name: str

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

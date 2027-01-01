"""Async Paystack HTTP client (Teeket-shaped API surface)."""

import hashlib
import hmac
from typing import Any

import httpx
from django.conf import settings

from apps.billing.payment_gateways.base import (
    CheckoutSession,
    PaymentGatewayError,
    PaymentGatewayNotConfiguredError,
    VerifiedTransaction,
)
from apps.billing.payment_gateways.paystack.models import (
    PaystackTransaction,
    PaystackTransactionVerify,
)
from apps.common.db import release_db_connection


def _base_url() -> str:
    return settings.PAYSTACK_BASE_URL.rstrip("/")


class PaystackNotConfiguredError(PaymentGatewayNotConfiguredError):
    pass


class PaystackError(PaymentGatewayError):
    @property
    def is_duplicate_reference(self) -> bool:
        return self.provider_message.casefold() == "duplicate transaction reference"


def paystack_configured() -> bool:
    return bool(getattr(settings, "PAYSTACK_SECRET_KEY", ""))


def _headers() -> dict[str, str]:
    secret = getattr(settings, "PAYSTACK_SECRET_KEY", "") or ""
    if not secret:
        raise PaystackNotConfiguredError("PAYSTACK_SECRET_KEY is not set.")

    return {
        "Authorization": f"Bearer {secret}",
        "Content-Type": "application/json",
    }


class PaystackGateway:
    name = "paystack"
    callback_path = "/api/v1/billing/payments/return"

    def is_configured(self) -> bool:
        return paystack_configured()

    async def initialize_checkout(
        self,
        *,
        email: str,
        amount_cents: int,
        reference: str,
        currency: str = "NGN",
        callback_url: str = "",
        metadata: dict[str, Any] | None = None,
    ) -> CheckoutSession:
        """Start a Paystack payment and return the page to send the payer to.

        Every failure becomes a ``PaystackError`` with a status, so callers can tell a
        timeout from a refusal. Paystack may answer 200 with ``status: false``, so the
        body is checked too.
        """

        if amount_cents <= 0:
            raise PaystackError("amount_cents must be positive")

        if not paystack_configured():
            raise PaystackNotConfiguredError("PAYSTACK_SECRET_KEY is not set.")

        payload: dict[str, Any] = {
            "email": email
            or getattr(settings, "DEFAULT_FROM_EMAIL", "no-reply@kora.cx"),
            "amount": amount_cents,
            "currency": currency,
            "reference": reference,
            "channels": ["card", "bank", "ussd", "qr", "mobile_money", "bank_transfer"],
            "metadata": metadata or {},
        }

        if callback_url:
            payload["callback_url"] = callback_url

        try:
            await release_db_connection()
            async with httpx.AsyncClient(timeout=30.0) as client:
                response = await client.post(
                    f"{_base_url()}/transaction/initialize",
                    headers=_headers(),
                    json=payload,
                )
        except httpx.TimeoutException as exc:
            raise PaystackError(
                "Paystack initialize timed out.", status_code=504
            ) from exc
        except httpx.TransportError as exc:
            raise PaystackError(
                "Paystack initialize is unavailable.", status_code=503
            ) from exc

        try:
            body = response.json() if response.content else {}
        except ValueError as exc:
            raise PaystackError(
                "Paystack initialize returned an invalid response.",
                status_code=response.status_code,
            ) from exc

        if response.status_code >= 400 or not body.get("status"):
            provider_message = body.get("message")
            detail = (
                f": {provider_message[:300]}"
                if isinstance(provider_message, str)
                else ""
            )

            raise PaystackError(
                f"Paystack initialize failed ({response.status_code}){detail}",
                status_code=response.status_code,
                body=body,
            )

        parsed = PaystackTransaction.model_validate(body)
        data = parsed.data
        if data is None or not data.authorization_url or not data.reference:
            raise PaystackError(
                "Paystack initialize missing authorization_url",
                status_code=response.status_code,
                body=body,
            )

        return CheckoutSession(
            reference=data.reference,
            authorization_url=data.authorization_url,
            access_code=data.access_code or "",
            raw=body,
        )

    async def verify_transaction(self, reference: str) -> VerifiedTransaction:
        """Ask Paystack what really happened to a payment.

        A webhook only says something happened. This is the answer that money decisions
        rely on.
        """

        if not paystack_configured():
            raise PaystackNotConfiguredError("PAYSTACK_SECRET_KEY is not set.")

        try:
            await release_db_connection()
            async with httpx.AsyncClient(timeout=30.0) as client:
                response = await client.get(
                    f"{_base_url()}/transaction/verify/{reference}",
                    headers=_headers(),
                )
        except httpx.TimeoutException as exc:
            raise PaystackError(
                "Paystack verification timed out.", status_code=504
            ) from exc
        except httpx.TransportError as exc:
            raise PaystackError(
                "Paystack verification is unavailable.", status_code=503
            ) from exc

        try:
            body = response.json() if response.content else {}
        except ValueError as exc:
            raise PaystackError(
                "Paystack verification returned an invalid response.",
                status_code=response.status_code,
            ) from exc

        if response.status_code >= 400 or not body.get("status"):
            raise PaystackError(
                f"Paystack verify failed ({response.status_code})",
                status_code=response.status_code,
                body=body,
            )

        parsed = PaystackTransactionVerify.model_validate(body)
        data = parsed.data
        if data is None:
            raise PaystackError(
                "Paystack verify missing data",
                status_code=response.status_code,
                body=body,
            )

        return VerifiedTransaction(
            reference=data.reference or reference,
            status=str(data.status or ""),
            amount_cents=int(data.amount or 0),
            currency=str(data.currency or ""),
            raw=body,
        )

    def verify_webhook_signature(self, *, body: bytes, signature_header: str) -> bool:
        secret = getattr(settings, "PAYSTACK_SECRET_KEY", "") or ""
        if not secret:
            return bool(getattr(settings, "DEBUG", False))
        if not signature_header:
            return False

        digest = hmac.new(
            secret.encode("utf-8"),
            msg=body,
            digestmod=hashlib.sha512,
        ).hexdigest()

        return hmac.compare_digest(digest, signature_header)


# Module-level helpers matching Teeket's functional style.
_gateway = PaystackGateway()


async def charge_amount(
    *,
    email: str,
    amount_cents: int,
    reference: str,
    currency: str = "NGN",
    callback_url: str = "",
    metadata: dict[str, Any] | None = None,
) -> CheckoutSession:
    return await _gateway.initialize_checkout(
        email=email,
        amount_cents=amount_cents,
        reference=reference,
        currency=currency,
        callback_url=callback_url,
        metadata=metadata,
    )


async def verify_transaction(reference: str) -> VerifiedTransaction:
    return await _gateway.verify_transaction(reference)

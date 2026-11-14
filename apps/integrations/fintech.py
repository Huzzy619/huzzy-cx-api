"""Tenant-scoped fintech transaction adapter.

The voicebot never invents a transaction outcome. When no integration is
configured this module returns the explicit ``unknown`` provider, so the model
can only relay "I couldn't check that" and offer a handoff.

When ``FINTECH_TRANSACTION_BASE_URL`` is configured, the provider calls the
partner's transaction API over HTTPS with a tenant-scoped credential. The
response is mapped into the platform's small, stable status vocabulary; an
unrecognised provider status is reported as ``unknown`` rather than guessed.
"""

from __future__ import annotations

from typing import Any

import httpx
from django.conf import settings

from apps.voice_agents.providers import (
    TransactionStatus,
    TransactionStatusProvider,
    UnavailableTransactionProvider,
)

# Partner status -> platform status. Unknown values deliberately fall through
# to "unknown"; the platform never maps an unrecognised code to success.
_STATUS_MAP = {
    "pending": "pending",
    "processing": "pending",
    "successful": "successful",
    "success": "successful",
    "completed": "successful",
    "failed": "failed",
    "declined": "failed",
    "reversed": "reversed",
    "reversal": "reversed",
}

_MESSAGES = {
    "pending": "That transaction is still being processed.",
    "successful": "That transaction was successful.",
    "failed": "That transaction did not go through.",
    "reversed": "That transaction was reversed.",
    "unknown": (
        "I couldn't retrieve that transaction right now. "
        "I can pass you to a colleague who can check it."
    ),
}


class HttpTransactionProvider:
    """Calls a partner transaction API. Credentials come from settings."""

    def __init__(self, *, base_url: str, api_key: str, timeout: float = 5.0) -> None:
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._timeout = timeout

    async def get_status(
        self, *, organisation, customer, reference: str
    ) -> TransactionStatus:
        headers = {"Accept": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        # The organisation is sent so the partner can scope the lookup; it is
        # never used as the sole authorization decision.
        headers["X-Organisation-Id"] = str(organisation.id)

        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                response = await client.get(
                    f"{self._base_url}/transactions/{reference}",
                    headers=headers,
                )
        except httpx.HTTPError:
            return _unknown(reference)

        if response.status_code == 404:
            return TransactionStatus(
                reference=reference,
                status="unknown",
                customer_message="I couldn't find a transaction with that reference.",
            )
        if response.status_code >= 400:
            return _unknown(reference)

        try:
            payload: Any = response.json()
        except ValueError:
            return _unknown(reference)
        if not isinstance(payload, dict):
            return _unknown(reference)

        raw_status = str(payload.get("status", "")).lower()
        status = _STATUS_MAP.get(raw_status, "unknown")
        return TransactionStatus(
            reference=str(payload.get("reference", reference)),
            status=status,
            customer_message=_MESSAGES[status],
            amount_display=_optional_str(payload.get("amount_display")),
            currency=_optional_str(payload.get("currency")),
        )


def _unknown(reference: str) -> TransactionStatus:
    return TransactionStatus(
        reference=reference,
        status="unknown",
        customer_message=_MESSAGES["unknown"],
    )


def _optional_str(value: Any) -> str | None:
    return None if value is None else str(value)


def build_transaction_provider() -> TransactionStatusProvider:
    base_url = getattr(settings, "FINTECH_TRANSACTION_BASE_URL", "") or ""
    if not base_url:
        return UnavailableTransactionProvider()
    return HttpTransactionProvider(
        base_url=base_url,
        api_key=getattr(settings, "FINTECH_TRANSACTION_API_KEY", "") or "",
        timeout=float(getattr(settings, "FINTECH_TRANSACTION_TIMEOUT", 5.0)),
    )

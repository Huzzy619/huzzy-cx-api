"""Thin async Lago HTTP client (OpenAPI shapes). Self-hosted Free Forever.

Use it as ``async with LagoClient() as client: await client.create_event(...)``.
"""

from __future__ import annotations

import logging
from typing import Any

import httpx
from django.conf import settings

logger = logging.getLogger(__name__)


class LagoNotConfiguredError(RuntimeError):
    """Raised when LAGO_API_URL / LAGO_API_KEY are missing."""


class LagoAPIError(RuntimeError):
    def __init__(
        self, message: str, *, status_code: int | None = None, body: Any = None
    ):
        super().__init__(message)
        self.status_code = status_code
        self.body = body


def lago_configured() -> bool:
    return bool(
        getattr(settings, "LAGO_API_URL", "") and getattr(settings, "LAGO_API_KEY", "")
    )


class LagoClient:
    def __init__(
        self,
        *,
        base_url: str | None = None,
        api_key: str | None = None,
        timeout: float = 30.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.base_url = (base_url or getattr(settings, "LAGO_API_URL", "")).rstrip("/")
        self.api_key = api_key or getattr(settings, "LAGO_API_KEY", "")
        if not self.base_url or not self.api_key:
            raise LagoNotConfiguredError("LAGO_API_URL and LAGO_API_KEY are required.")
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            base_url=f"{self.base_url}/api/v1",
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            timeout=timeout,
        )

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def __aenter__(self) -> LagoClient:
        return self

    async def __aexit__(self, *args) -> None:
        await self.aclose()

    async def _request(
        self, method: str, path: str, *, json: dict | None = None
    ) -> dict:
        response = await self._client.request(method, path, json=json)
        if response.status_code >= 400:
            try:
                body = response.json()
            except Exception:  # noqa: BLE001
                body = response.text
            raise LagoAPIError(
                f"Lago {method} {path} failed ({response.status_code})",
                status_code=response.status_code,
                body=body,
            )
        if not response.content:
            return {}
        return response.json()

    async def create_customer(
        self,
        *,
        external_id: str,
        name: str,
        email: str = "",
        currency: str = "NGN",
    ) -> dict:
        payload: dict[str, Any] = {
            "customer": {
                "external_id": external_id,
                "name": name,
                "currency": currency,
            }
        }
        if email:
            payload["customer"]["email"] = email
        return await self._request("POST", "/customers", json=payload)

    async def create_subscription(
        self,
        *,
        external_customer_id: str,
        plan_code: str,
        external_id: str,
        billing_time: str = "calendar",
    ) -> dict:
        return await self._request(
            "POST",
            "/subscriptions",
            json={
                "subscription": {
                    "external_customer_id": external_customer_id,
                    "plan_code": plan_code,
                    "external_id": external_id,
                    "billing_time": billing_time,
                }
            },
        )

    async def create_wallet(
        self,
        *,
        external_customer_id: str,
        rate_amount: str,
        currency: str,
        code: str = "kora_prepaid",
        name: str = "Kora prepaid",
        granted_credits: str | None = "0",
        paid_credits: str | None = None,
    ) -> dict:
        wallet: dict[str, Any] = {
            "external_customer_id": external_customer_id,
            "rate_amount": rate_amount,
            "currency": currency,
            "code": code,
            "name": name,
        }
        if paid_credits is not None:
            wallet["paid_credits"] = paid_credits
        elif granted_credits is not None:
            wallet["granted_credits"] = granted_credits
        return await self._request("POST", "/wallets", json={"wallet": wallet})

    async def create_wallet_transaction(
        self,
        *,
        wallet_id: str,
        paid_credits: str | None = None,
        granted_credits: str | None = None,
        invoice_requires_successful_payment: bool = True,
        metadata: list[dict[str, str]] | None = None,
    ) -> dict:
        tx: dict[str, Any] = {
            "wallet_id": wallet_id,
            "invoice_requires_successful_payment": invoice_requires_successful_payment,
        }
        if paid_credits is not None:
            tx["paid_credits"] = paid_credits
        if granted_credits is not None:
            tx["granted_credits"] = granted_credits
        if metadata:
            tx["metadata"] = metadata
        return await self._request(
            "POST", "/wallet_transactions", json={"wallet_transaction": tx}
        )

    async def create_event(
        self,
        *,
        transaction_id: str,
        external_subscription_id: str,
        code: str,
        timestamp: int | float | str | None = None,
        properties: dict | None = None,
    ) -> dict:
        event: dict[str, Any] = {
            "transaction_id": transaction_id,
            "external_subscription_id": external_subscription_id,
            "code": code,
        }
        if timestamp is not None:
            event["timestamp"] = timestamp
        if properties:
            event["properties"] = properties
        return await self._request("POST", "/events", json={"event": event})

    async def update_invoice_payment_status(
        self,
        *,
        lago_invoice_id: str,
        payment_status: str,
    ) -> dict:
        return await self._request(
            "PUT",
            f"/invoices/{lago_invoice_id}",
            json={"invoice": {"payment_status": payment_status}},
        )

    async def get_invoice(self, *, lago_invoice_id: str) -> dict:
        return await self._request("GET", f"/invoices/{lago_invoice_id}")

    async def list_invoices(
        self,
        *,
        external_customer_id: str | None = None,
        payment_status: str | None = None,
        per_page: int = 20,
        page: int = 1,
    ) -> dict:
        params: list[str] = [f"per_page={per_page}", f"page={page}"]
        if external_customer_id:
            params.append(f"external_customer_id={external_customer_id}")
        if payment_status:
            params.append(f"payment_status={payment_status}")
        query = "&".join(params)
        return await self._request("GET", f"/invoices?{query}")


def get_lago_client() -> LagoClient:
    return LagoClient()


def extract_invoice_id_from_wallet_tx(response: dict) -> str:
    """Best-effort Lago invoice id from a wallet_transaction create/list payload."""

    def _from_obj(obj: dict) -> str:
        for key in ("lago_invoice_id", "invoice_id"):
            raw = obj.get(key)
            if raw:
                return str(raw)
        invoice = obj.get("invoice")
        if isinstance(invoice, dict):
            for key in ("lago_id", "id"):
                if invoice.get(key):
                    return str(invoice[key])
        ids = obj.get("invoice_ids") or obj.get("lago_invoice_ids") or []
        if isinstance(ids, list) and ids:
            return str(ids[0])
        return ""

    if not isinstance(response, dict):
        return ""
    for key in ("wallet_transaction", "wallet_transactions"):
        block = response.get(key)
        if isinstance(block, dict):
            found = _from_obj(block)
            if found:
                return found
        if isinstance(block, list) and block:
            found = _from_obj(block[0] if isinstance(block[0], dict) else {})
            if found:
                return found
    return _from_obj(response)

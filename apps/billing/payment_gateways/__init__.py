"""Payment gateway registry — swap providers without changing billing callers."""

from __future__ import annotations

from apps.billing.payment_gateways.base import PaymentGateway
from apps.billing.payment_gateways.paystack import PaystackGateway

_GATEWAYS: dict[str, PaymentGateway] = {
    "paystack": PaystackGateway(),
}


def get_gateway(name: str | None = None) -> PaymentGateway:
    """Return a gateway by name (default: paystack)."""

    key = (name or "paystack").strip().lower() or "paystack"
    try:
        return _GATEWAYS[key]
    except KeyError as exc:
        raise ValueError(f"Unknown payment gateway: {key}") from exc


def register_gateway(name: str, gateway: PaymentGateway) -> None:
    _GATEWAYS[name.strip().lower()] = gateway

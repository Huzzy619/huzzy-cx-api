"""Payment gateway registry — swap providers without changing billing callers.

``PAYMENT_GATEWAY`` picks the default; a new provider implements
``PaymentGateway`` and is added to ``_GATEWAYS`` (or registered at startup).
"""

from django.conf import settings

from apps.billing.payment_gateways.base import PaymentGateway
from apps.billing.payment_gateways.paystack import PaystackGateway

_GATEWAYS: dict[str, PaymentGateway] = {
    "paystack": PaystackGateway(),
}


def get_gateway(name: str | None = None) -> PaymentGateway:
    """Return a gateway by name, or the one ``PAYMENT_GATEWAY`` selects."""

    key = (name or settings.PAYMENT_GATEWAY).strip().lower()
    try:
        return _GATEWAYS[key]
    except KeyError as exc:
        raise ValueError(f"Unknown payment gateway: {key}") from exc


def register_gateway(name: str, gateway: PaymentGateway) -> None:
    _GATEWAYS[name.strip().lower()] = gateway

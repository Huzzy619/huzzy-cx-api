"""PAYMENT_GATEWAY picks the gateway; an unknown name fails loudly."""

import pytest

from apps.billing.payment_gateways import get_gateway, register_gateway
from apps.billing.payment_gateways.base import PaymentGatewayError
from apps.billing.payment_gateways.paystack.client import PaystackError

pytestmark = pytest.mark.unit


class _FakeGateway:
    name = "fake"
    callback_path = "/api/v1/billing/fake/callback"

    def is_configured(self) -> bool:
        return True


def test_setting_selects_the_default_gateway(settings):
    register_gateway("fake", _FakeGateway())
    settings.PAYMENT_GATEWAY = "fake"
    assert get_gateway().name == "fake"
    settings.PAYMENT_GATEWAY = "paystack"
    assert get_gateway().name == "paystack"


def test_unknown_gateway_is_an_error(settings):
    settings.PAYMENT_GATEWAY = "nope"
    with pytest.raises(ValueError, match="Unknown payment gateway"):
        get_gateway()


def test_paystack_errors_are_generic_gateway_errors():
    exc = PaystackError(
        "dup", status_code=400, body={"message": "Duplicate Transaction Reference"}
    )
    assert isinstance(exc, PaymentGatewayError)
    assert exc.is_duplicate_reference

"""Custom chat only calls public addresses and only trusts signed messages."""

import pytest
import respx

from apps.billing.models import BillingCustomerLink
from apps.common.exceptions import ValidationError
from apps.messaging.adapters.generic_webhook import GenericWebhookMessagingAdapter
from apps.messaging.models import MessagingChannel
from apps.messaging.ports import CanonicalOutboundMessage
from apps.messaging.services.connect import connect_channel

pytestmark = pytest.mark.security

PUBLIC = "https://93.184.216.34/messages"
PRIVATE = [
    "http://api:8000/x",
    "https://127.0.0.1/x",
    "https://169.254.169.254/latest/meta-data/",
    "https://10.0.0.5/x",
]


async def _connect(organisation, contact_centre, **fields):
    await BillingCustomerLink.objects.acreate(
        organisation=organisation,
        external_customer_id=f"org:{organisation.id}",
        external_subscription_id=f"org:{organisation.id}:default",
        plan_code="kora_enterprise_monthly",
    )
    return await connect_channel(
        organisation_id=organisation.id,
        contact_centre_id=contact_centre.id,
        provider_type="generic_webhook",
        **{"outbound_url": PUBLIC, "signing_secret": "a-long-secret", **fields},
    )


@pytest.mark.parametrize("url", PRIVATE)
async def test_a_private_address_cannot_be_saved(organisation, contact_centre, url):
    with pytest.raises(ValidationError):
        await _connect(organisation, contact_centre, outbound_url=url)
    assert not await MessagingChannel.objects.aexists()


async def test_a_signing_secret_is_required(organisation, contact_centre):
    with pytest.raises(ValidationError, match="signing secret"):
        await _connect(organisation, contact_centre, signing_secret="  ")
    assert not await MessagingChannel.objects.aexists()


async def test_a_public_address_with_a_secret_connects(organisation, contact_centre):
    assert (await _connect(organisation, contact_centre))["status"] == "active"


@pytest.mark.parametrize("url", PRIVATE)
@respx.mock
async def test_a_private_address_saved_earlier_is_never_called(url):
    with pytest.raises(ValidationError):
        await GenericWebhookMessagingAdapter().send_outbound(
            message=CanonicalOutboundMessage(to="u1", body="hi"),
            channel_config={"outbound_url": url},
            access_token="",
        )

    assert respx.calls.call_count == 0


def test_an_unsigned_message_is_refused():
    accepted = GenericWebhookMessagingAdapter().verify_signature(
        body=b"{}", signature_header=None, secret=""
    )
    assert accepted is False

"""S34: POST /public/leads saves the lead, emails sales when configured, confirms to the visitor."""

from unittest import mock

import pytest
from django.core.cache import cache
from django.test import override_settings
from ninja.testing import TestAsyncClient

from apps.leads.models import Lead
from apps.notifications.models import MessageLog

pytestmark = pytest.mark.integration

VALID = {
    "name": "Ada Lovelace",
    "email": "ada@example.com",
    "company": "Analytical Ltd",
    "message": "We take 2,000 calls a day.",
    "source": "contact",
}


@pytest.fixture(autouse=True)
def _clear_throttle():
    cache.clear()
    with mock.patch("workers.notification_tasks.deliver_message.delay"):
        yield


def _client():
    from config.api import api

    return TestAsyncClient(api)


@override_settings(SALES_LEADS_EMAIL="sales@kora.test")
async def test_lead_is_saved_and_both_emails_are_queued(db):
    response = await _client().post("/public/leads", json=VALID)
    assert response.status_code == 201
    body = response.json()
    assert body["received"] is True
    assert "ada@example.com" not in str(body)  # PII never echoed

    lead = await Lead.objects.aget(email="ada@example.com")
    assert lead.delivery_status == Lead.Delivery.QUEUED
    sales = await MessageLog.objects.aget(pk=lead.sales_message_log_id)
    assert sales.recipient == "sales@kora.test"
    assert sales.template == "leads/sales_notification"
    confirmation = await MessageLog.objects.aget(pk=lead.confirmation_message_log_id)
    assert confirmation.recipient == "ada@example.com"


@override_settings(SALES_LEADS_EMAIL="")
async def test_without_sales_address_the_lead_is_saved_and_marked_not_emailed(
    db, caplog
):
    response = await _client().post(
        "/public/leads", json={**VALID, "source": "book_demo"}
    )
    assert response.status_code == 201
    lead = await Lead.objects.aget(email="ada@example.com")
    assert lead.delivery_status == Lead.Delivery.NOT_CONFIGURED
    assert lead.sales_message_log_id is None
    assert "SALES_LEADS_EMAIL is unset" in caplog.text


async def test_honeypot_is_rejected_and_nothing_saved(db):
    response = await _client().post(
        "/public/leads", json={**VALID, "website": "spam.example"}
    )
    assert response.status_code == 400
    assert not await Lead.objects.aexists()


async def test_invalid_email_is_rejected(db):
    response = await _client().post(
        "/public/leads", json={**VALID, "email": "not-an-email"}
    )
    assert response.status_code == 422
    assert not await Lead.objects.aexists()


@override_settings(SALES_LEADS_EMAIL="")
async def test_rate_limited_per_ip(db):
    client = _client()
    statuses = [
        (
            await client.post("/public/leads", json=VALID, REMOTE_ADDR="198.51.100.7")
        ).status_code
        for _ in range(6)
    ]
    assert statuses[:5] == [201] * 5
    assert statuses[5] == 429

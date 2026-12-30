"""S34 · ACT-55: the public rate card reports the rates the platform charges."""

import pytest
from django.test import override_settings
from ninja.testing import TestAsyncClient

pytestmark = pytest.mark.integration


@override_settings(
    LAGO_WALLET_RATE_AMOUNT="1",
    CAMPAIGN_PROVISIONAL_CREDITS_PER_CONNECTED_MINUTE=12,
    WHATSAPP_VOICE_CREDITS_PER_CALL=40,
    TEXT_AGENT_CREDITS_PER_1K_TOKENS=1.0,
)
async def test_rate_card_is_public_and_matches_settings(db):
    from config.api import api

    body = (await TestAsyncClient(api).get("/rate-card")).json()
    rates = {row["key"]: row["credits"] for row in body["rates"]}
    assert body["credit_price"] == 1.0
    assert rates == {"voice_minute": 12, "whatsapp_voice_call": 40, "ai_messaging": 1.0}

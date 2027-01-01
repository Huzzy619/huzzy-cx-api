"""Agents are told the date, so they can tell a past deadline from a future one."""

from datetime import UTC, datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest

from apps.voice_agents.prompting import DEFAULT_IDENTITY
from apps.voice_agents.services.sessions.call_clock import local_now, with_clock

pytestmark = pytest.mark.integration

LATE_EVENING_UTC = datetime(2026, 12, 23, 23, 30, tzinfo=UTC)


def test_the_agent_and_its_sub_agents_know_the_date():
    now = LATE_EVENING_UTC.astimezone(ZoneInfo("Africa/Lagos"))

    config = {
        "system_prompt": "You are Ada.",
        "sub_agents": [
            {"name": "Billing", "system_prompt": "You are Sam."},
            {"name": "Empty", "system_prompt": ""},
        ],
    }

    result = with_clock(config, now)

    assert result["system_prompt"].startswith("You are Ada.")
    # Half past eleven at night UTC is already the next day in Lagos.
    assert "Thursday, 24 December 2026 at 00:30" in result["system_prompt"]
    assert "24 December 2026" in result["sub_agents"][0]["system_prompt"]
    assert result["sub_agents"][1]["system_prompt"] == ""
    assert config["system_prompt"] == "You are Ada."  # the saved config is untouched


def test_an_empty_prompt_keeps_the_default_identity():
    result = with_clock({"system_prompt": ""}, LATE_EVENING_UTC)
    assert result["system_prompt"].startswith(DEFAULT_IDENTITY.strip()[:20])


@pytest.mark.django_db
async def test_the_contact_centre_time_zone_wins(organisation, contact_centre):
    organisation.default_timezone = "Africa/Lagos"
    await organisation.asave(update_fields=["default_timezone"])
    contact_centre.timezone = "Asia/Tokyo"
    await contact_centre.asave(update_fields=["timezone"])

    with patch("django.utils.timezone.now", return_value=LATE_EVENING_UTC):
        at_centre = await local_now(
            organisation_id=organisation.id, contact_centre_id=contact_centre.id
        )
        at_organisation = await local_now(organisation_id=organisation.id)

    assert at_centre.hour == 8
    assert at_organisation.hour == 0


@pytest.mark.django_db
async def test_an_unknown_time_zone_falls_back_to_utc(organisation):
    organisation.default_timezone = "Nowhere/Land"
    await organisation.asave(update_fields=["default_timezone"])
    now = await local_now(organisation_id=organisation.id)
    assert str(now.tzinfo) == "UTC"

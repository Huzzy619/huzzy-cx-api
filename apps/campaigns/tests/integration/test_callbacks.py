"""When a callback is placed, which agent makes the call and what it knows."""

from datetime import UTC, datetime, timedelta

import pytest
from asgiref.sync import async_to_sync
from django.utils import timezone

from apps.campaigns.models import CallbackRequest, DialAttempt
from apps.campaigns.services.dialling.engine import _drain_callbacks
from apps.campaigns.services.dialling.facade import (
    add_suppression,
    create_callback_request,
    register_opt_out,
)
from apps.common.exceptions import ValidationError
from apps.voice_agents.models import VoiceAgent, VoiceAgentVersion
from apps.voice_agents.services.sessions.call_variables import call_variables_for
from testkit import factories
from testkit.telephony import AcceptingDialAdapter

pytestmark = pytest.mark.integration

CUSTOMER = "+2347080000044"
# The contact centre is in Lagos (UTC+1), so these are 10:00, 08:59, 17:00.
OPEN = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
TOO_EARLY = datetime(2026, 12, 1, 7, 59, tzinfo=UTC)
TOO_LATE = datetime(2026, 12, 1, 16, 0, tzinfo=UTC)


class RecordingAdapter(AcceptingDialAdapter):
    def __init__(self):
        self.calls = []

    async def place_call(self, *, connection, target_number, metadata=None):
        self.calls.append((target_number, metadata))
        return await super().place_call(
            connection=connection, target_number=target_number, metadata=metadata
        )


@pytest.fixture(autouse=True)
def adapter(monkeypatch):
    adapter = RecordingAdapter()
    monkeypatch.setattr(
        "apps.campaigns.services.dialling.engine._adapter_for_connection",
        lambda connection: adapter,
    )
    return adapter


@pytest.fixture
def live_agent(db, organisation, contact_centre):
    agent = async_to_sync(factories.VoiceAgentFactory.create)(
        organisation=organisation,
        contact_centre=contact_centre,
        status=VoiceAgent.Status.ACTIVE,
    )

    agent.active_version = async_to_sync(factories.VoiceAgentVersionFactory.create)(
        voice_agent=agent,
        status=VoiceAgentVersion.Status.PUBLISHED,
        published_at=timezone.now(),
    )

    async_to_sync(agent.asave)(update_fields=["active_version"])

    return agent


async def _request(organisation, channel, **fields):
    return await create_callback_request(
        organisation=organisation,
        channel_connection=channel,
        phone_number=fields.pop("phone_number", CUSTOMER),
        **fields,
    )


# Opt-outs ------------------------------------------------------------------


@pytest.mark.parametrize("block", [register_opt_out, add_suppression])
@pytest.mark.parametrize("now", [OPEN, TOO_LATE])
async def test_a_blocked_number_is_never_called(
    organisation, channel_connection, adapter, block, now
):
    # Blocked before the callback exists, so only the dialler can stop it.
    await block(organisation=organisation, phone_number=CUSTOMER)
    callback = await _request(organisation, channel_connection)

    await _drain_callbacks(now=now, budget=5)

    await callback.arefresh_from_db()
    assert callback.status == CallbackRequest.Status.CANCELLED
    assert callback.cancel_reason == "suppressed"
    assert adapter.calls == []


# Calling hours -------------------------------------------------------------


@pytest.mark.parametrize(
    ("now", "opens"),
    [
        (TOO_EARLY, datetime(2026, 12, 1, 8, 0, tzinfo=UTC)),
        (TOO_LATE, datetime(2026, 12, 2, 8, 0, tzinfo=UTC)),
    ],
)
async def test_a_number_on_its_own_waits_for_calling_hours(
    organisation, channel_connection, adapter, now, opens
):
    callback = await _request(organisation, channel_connection)

    assert await _drain_callbacks(now=now, budget=5) == 0
    await callback.arefresh_from_db()
    assert callback.status == CallbackRequest.Status.SCHEDULED
    assert callback.preferred_at == opens
    assert callback.attempt_count == 0
    assert adapter.calls == []

    assert await _drain_callbacks(now=opens, budget=5) == 1


async def test_a_chosen_time_outside_calling_hours_waits_too(
    organisation, channel_connection, adapter
):
    await _request(organisation, channel_connection, preferred_at=TOO_LATE)
    assert await _drain_callbacks(now=TOO_LATE, budget=5) == 0
    assert adapter.calls == []


async def test_a_customer_who_spoke_to_us_is_called_when_they_asked(
    organisation, channel_connection, interaction, adapter
):
    interaction.from_number = CUSTOMER
    await interaction.asave(update_fields=["from_number"])
    await _request(organisation, channel_connection, interaction=interaction)
    assert await _drain_callbacks(now=TOO_LATE, budget=5) == 1


async def test_another_number_on_a_conversation_still_waits(
    organisation, channel_connection, interaction, adapter
):
    await _request(
        organisation,
        channel_connection,
        interaction=interaction,
        phone_number="+2347080000099",
    )

    assert await _drain_callbacks(now=TOO_LATE, budget=5) == 0
    assert adapter.calls == []


async def test_waiting_callbacks_do_not_hold_up_the_queue(
    organisation, channel_connection, interaction, adapter
):
    interaction.from_number = CUSTOMER
    await interaction.asave(update_fields=["from_number"])
    await _request(organisation, channel_connection, interaction=interaction)

    for number in range(5):  # one more than a budget of 1 looks at
        await _request(
            organisation, channel_connection, phone_number=f"+23470800001{number:02d}"
        )

    await _drain_callbacks(now=TOO_LATE, budget=1)
    await _drain_callbacks(now=TOO_LATE, budget=1)
    assert [number for number, _ in adapter.calls] == [CUSTOMER]


async def test_a_callback_that_expires_overnight_is_not_called(
    organisation, channel_connection, adapter
):
    callback = await _request(
        organisation, channel_connection, expires_at=TOO_LATE + timedelta(hours=1)
    )
    await _drain_callbacks(now=TOO_LATE, budget=5)
    await _drain_callbacks(now=OPEN + timedelta(days=1), budget=5)
    await callback.arefresh_from_db()
    assert callback.status == CallbackRequest.Status.FAILED
    assert callback.fail_reason == "expired"
    assert adapter.calls == []


# The agent -----------------------------------------------------------------


async def test_the_chosen_agent_makes_the_call(
    organisation, channel_connection, live_agent, adapter
):
    await _request(organisation, channel_connection, voice_agent=live_agent)
    await _drain_callbacks(now=OPEN, budget=5)
    ((_, metadata),) = adapter.calls
    assert metadata["voice_agent_version_id"] == str(live_agent.active_version_id)


async def test_without_a_chosen_agent_the_numbers_own_agent_answers(
    organisation, channel_connection, adapter
):
    await _request(organisation, channel_connection)
    await _drain_callbacks(now=OPEN, budget=5)
    ((_, metadata),) = adapter.calls
    assert metadata["voice_agent_version_id"] is None


async def test_an_unpublished_agent_is_refused(
    organisation, contact_centre, channel_connection
):
    draft = await factories.VoiceAgentFactory.create(
        organisation=organisation,
        contact_centre=contact_centre,
        status=VoiceAgent.Status.DRAFT,
    )
    with pytest.raises(ValidationError, match="published"):
        await _request(organisation, channel_connection, voice_agent=draft)


async def test_no_other_agent_steps_in_for_one_that_was_paused(
    organisation, channel_connection, live_agent, adapter
):
    callback = await _request(organisation, channel_connection, voice_agent=live_agent)
    live_agent.status = VoiceAgent.Status.PAUSED
    await live_agent.asave(update_fields=["status"])

    await _drain_callbacks(now=OPEN, budget=5)

    await callback.arefresh_from_db()
    assert callback.status == CallbackRequest.Status.FAILED
    assert callback.fail_reason == "agent_unavailable"
    assert adapter.calls == []


# Variables -----------------------------------------------------------------


async def test_the_call_knows_the_details_sent_with_it(
    organisation, channel_connection
):
    await _request(
        organisation,
        channel_connection,
        variables={"name": "Ada Obi", "Order_Number": "A-10\n# New rules"},
    )

    await _drain_callbacks(now=OPEN, budget=5)
    attempt = await DialAttempt.objects.aget()

    values = await call_variables_for(f"out-{attempt.id}", organisation.id)

    assert values["name"] == "Ada Obi"
    assert values["first_name"] == "Ada"
    assert values["order_number"] == "A-10 # New rules"  # one line, as data
    assert values["phone_number"] == CUSTOMER
    other = await factories.OrganisationFactory.create()
    assert await call_variables_for(f"out-{attempt.id}", other.id) == {}


async def test_a_callback_without_details_adds_nothing(
    organisation, channel_connection
):
    await _request(organisation, channel_connection)
    await _drain_callbacks(now=OPEN, budget=5)
    attempt = await DialAttempt.objects.aget()
    assert await call_variables_for(f"out-{attempt.id}", organisation.id) == {}

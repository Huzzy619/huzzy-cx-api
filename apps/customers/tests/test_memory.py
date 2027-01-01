"""What an agent is told about a customer's earlier conversations."""

from datetime import timedelta

import pytest
from asgiref.sync import async_to_sync
from django.utils import timezone

from apps.customers.services.memory import background_note, past_conversations
from apps.interactions.models import Interaction, InteractionEvent, InteractionSummary
from apps.messaging.models import Message, MessagingChannel
from testkit import factories

pytestmark = [pytest.mark.integration, pytest.mark.django_db]

NUMBER = "+2348030000001"
NOTE = "Wanted a replacement card. We promised it by Friday; it has not arrived."


@pytest.fixture
def now_call(organisation):
    return async_to_sync(_call)(organisation)


async def _call(organisation, **fields) -> Interaction:
    fields.setdefault("from_number", NUMBER)
    return await factories.InteractionFactory.create(
        organisation=organisation, **fields
    )


async def _past(
    organisation, *, topic="card delivery", note=NOTE, days=2, review="draft", **fields
) -> Interaction:
    row = await _call(organisation, status=Interaction.Status.COMPLETED, **fields)
    await Interaction.objects.filter(pk=row.pk).aupdate(
        created_at=timezone.now() - timedelta(days=days)
    )

    await InteractionSummary.objects.acreate(
        organisation=organisation,
        interaction=row,
        version=1,
        review_status=review,
        memory_topic=topic,
        memory_note=note,
    )

    return row


async def _customer(organisation, number=NUMBER):
    customer = await factories.CustomerFactory.create(organisation=organisation)
    await factories.CustomerIdentifierFactory.create(
        organisation=organisation, customer=customer, normalized_value=number
    )
    return customer


async def test_before_verification_only_the_topic_is_given(organisation, now_call):
    await _past(organisation)
    note = await background_note(now_call)
    assert "phone call: card delivery" in note
    assert "Friday" not in note
    assert "not verified" in note


async def test_after_verification_the_note_and_open_tickets_are_given(
    organisation, now_call
):
    customer = await _customer(organisation)
    await _past(organisation, customer=customer)
    await factories.SupportCaseFactory.create(
        organisation=organisation, customer=customer, reference="T-9", subject="Card"
    )
    note = await background_note(now_call, verified_customer_id=customer.pk)
    assert NOTE in note
    assert "Open ticket T-9: Card" in note
    assert "not verified" not in note


async def test_a_number_two_customers_share_gives_nothing(organisation, now_call):
    first = await _customer(organisation)
    second = await factories.CustomerFactory.create(organisation=organisation)
    await _past(organisation, customer=first)
    await _past(organisation, customer=second, note="Second person's secret.")

    assert await background_note(now_call) == ""
    note = await background_note(now_call, verified_customer_id=first.pk)
    assert NOTE in note
    assert "secret" not in note


async def test_someone_elses_unverified_call_is_not_given(organisation, now_call):
    """The verified person is not the only one known on this number."""

    first = await _customer(organisation)
    second = await factories.CustomerFactory.create(organisation=organisation)
    await _past(organisation, customer=second)
    await _past(organisation, note="Nobody was verified.")
    assert await background_note(now_call, verified_customer_id=first.pk) == ""


@pytest.mark.parametrize(
    "fields",
    [
        {"days": 120},
        {"review": "rejected"},
        {"is_simulation": True},
        {"metadata": {"origin": "direct_call"}},
        {"topic": "", "note": ""},
        {"from_number": "+2348030000002"},
    ],
)
async def test_what_is_never_remembered(organisation, now_call, fields):
    await _past(organisation, **fields)
    assert await background_note(now_call) == ""


async def test_another_organisation_is_never_read(now_call):
    await _past(await factories.OrganisationFactory.create())
    assert await background_note(now_call) == ""


@pytest.mark.parametrize("number", ["", "anonymous", "Restricted"])
async def test_a_withheld_number_matches_nobody(organisation, number):
    await _past(organisation, from_number=number)
    assert await background_note(await _call(organisation, from_number=number)) == ""


async def test_calls_and_whatsapp_share_the_note(organisation):
    await _past(organisation, from_number=NUMBER.removeprefix("+"))

    await _past(
        organisation,
        topic="branch hours",
        direction=Interaction.Direction.OUTBOUND,
        from_number="+23412345678",
        to_number=NUMBER,
    )

    chat = await _call(organisation, channel=Interaction.Channel.WHATSAPP)
    note = await background_note(chat)
    assert "card delivery" in note
    assert "branch hours" in note


async def test_only_the_three_newest_are_given(organisation, now_call):
    for days in (1, 2, 3, 4):
        await _past(organisation, topic=f"topic {'abcd'[days - 1]}", days=days)

    note = await background_note(now_call)
    assert "topic a" in note
    assert "topic c" in note
    assert "topic d" not in note


async def test_an_open_chat_shows_its_messages_only_once_verified(
    organisation, now_call
):
    customer = await _customer(organisation)

    chat = await _call(
        organisation,
        channel=Interaction.Channel.WHATSAPP,
        status=Interaction.Status.ACTIVE,
    )

    channel = await MessagingChannel.objects.acreate(
        organisation=organisation,
        contact_centre=chat.contact_centre,
        name="WhatsApp",
        channel_type="whatsapp",
        provider_type="meta_cloud",
        status="active",
    )

    await Message.objects.acreate(
        organisation=organisation,
        interaction=chat,
        channel=channel,
        direction=Message.Direction.INBOUND,
        body="My card 5399 8300 0000 0008 is lost",
    )

    before = await background_note(now_call)
    assert "still open" in before
    assert "lost" not in before

    after = await background_note(now_call, verified_customer_id=customer.pk)
    assert "Customer: My card [number hidden] is lost" in after


async def test_the_timeline_records_each_level_once(organisation, now_call):
    customer = await _customer(organisation)
    await _past(organisation)
    await background_note(now_call)
    await background_note(now_call)
    await background_note(now_call, verified_customer_id=customer.pk)

    levels = [
        row.payload["level"]
        async for row in InteractionEvent.objects.filter(
            interaction=now_call, event_type="agent.background_given"
        )
    ]

    assert sorted(levels) == ["topic_only", "verified"]


async def test_looking_up_reaches_further_back(organisation, now_call):
    customer = await _customer(organisation)
    await _past(organisation, customer=customer, days=200)
    found = await past_conversations(now_call, verified_customer_id=customer.pk)
    assert [row["what_happened"] for row in found["conversations"]] == [NOTE]


async def test_a_failure_never_stops_the_conversation(now_call, monkeypatch):
    async def broken(*args, **kwargs):
        raise RuntimeError("database trouble")

    monkeypatch.setattr("apps.customers.services.memory._note", broken)
    assert await background_note(now_call) == ""

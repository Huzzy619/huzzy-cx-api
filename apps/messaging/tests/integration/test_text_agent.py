"""The AI agent on WhatsApp and chat, with a planned model (no paid AI)."""

import json
from datetime import timedelta

import httpx
import pytest
import respx
from asgiref.sync import async_to_sync
from django.utils import timezone

from apps.agents.services.desk_messaging import conversation_for_desk
from apps.billing.models import CreditLedgerEntry, OrgCreditWallet
from apps.common.exceptions import NotFoundError, ServiceUnavailableError
from apps.common.outbox import OutboxEvent
from apps.contact_centres.models import ChannelConnection
from apps.integrations.models import SupportCase
from apps.interactions.models import CallTranscript, Interaction, InteractionAssignment
from apps.messaging.models import Message, MessageAsset, MessagingChannel, TextAgentTurn
from apps.messaging.services.text_agent import media, people
from apps.messaging.services.text_agent.closing import (
    OfferToPeopleService,
    close_conversation,
)
from apps.messaging.services.text_agent.prompt import without_sent_line
from apps.messaging.services.text_agent.session import answering_agent
from apps.messaging.services.text_agent.transcript import ensure_chat_transcript
from apps.messaging.services.text_agent.turn import (
    AnswerCustomerService,
    GiveUpTurnService,
)
from apps.voice_agents.models import VoiceAgent, VoiceSession, WorkspaceUsageCounter
from apps.voice_agents.services.testing import suite_engine
from apps.voice_agents.services.testing.suites import current_month
from testkit import factories

pytestmark = [pytest.mark.integration, pytest.mark.django_db]

OUT = "https://chat.example/out"


class PlannedModel:
    """Answers with the planned replies in order and keeps what it was shown."""

    def __init__(self):
        self.plan: list = []
        self.seen: list[list[dict]] = []
        self.tools: list[list[str]] = []

    def bind_tools(self, tools):
        self.tools.append([tool["function"]["name"] for tool in tools])
        return self

    async def ainvoke(self, messages):
        self.seen.append([dict(row) for row in messages])
        step = self.plan.pop(0) if self.plan else "Happy to help."
        if isinstance(step, Exception):
            raise step
        if callable(step):
            step = await step()
        if isinstance(step, str):
            return suite_engine._Msg(step, input_tokens=900, output_tokens=100)

        name, args = step
        return suite_engine._Msg(
            "",
            [{"name": name, "args": args, "id": "c1"}],
            input_tokens=900,
            output_tokens=100,
        )


@pytest.fixture
def model(monkeypatch) -> PlannedModel:
    planned = PlannedModel()
    monkeypatch.setattr(suite_engine, "agent_model", lambda config: planned)
    monkeypatch.setattr(suite_engine, "small_model", lambda config: planned)

    return planned


@pytest.fixture
def sent():
    """Replies the customer's chat system received."""

    with respx.mock(assert_all_called=False) as router:
        route = router.post(OUT).mock(
            side_effect=lambda request: httpx.Response(200, json={})
        )

        class Sent:
            @property
            def bodies(self) -> list[str]:
                return [json.loads(c.request.content)["text"] for c in route.calls]

            router_ = router

        yield Sent()


@pytest.fixture
def agent(organisation, contact_centre):
    return async_to_sync(_agent)(organisation, contact_centre)


async def _agent(organisation, contact_centre, **config) -> VoiceAgent:
    row = await factories.VoiceAgentFactory.create(
        organisation=organisation,
        contact_centre=contact_centre,
        status=VoiceAgent.Status.ACTIVE,
    )

    version = await factories.VoiceAgentVersionFactory.create(
        voice_agent=row, status="published"
    )
    version.config = {
        **version.config,
        "tools": [
            "search_approved_knowledge",
            "verify_caller_identity",
            "get_support_case",
            "raise_ticket",
            "request_human_handoff",
            "end_interaction",
            "switch_language",
        ],
        **config,
    }

    await version.asave()
    row.active_version = version
    await row.asave()

    return row


@pytest.fixture
def chat(organisation, contact_centre):
    """An open conversation on a Custom chat channel, Business plan."""

    return async_to_sync(_chat)(organisation, contact_centre)


async def _chat(organisation, contact_centre) -> Interaction:
    await factories.BillingCustomerLinkFactory.create(
        organisation=organisation, plan_code="kora_business_monthly"
    )

    connection = await factories.ChannelConnectionFactory.create(
        organisation=organisation,
        contact_centre=contact_centre,
        channel=ChannelConnection.Channel.WEBCHAT,
        provider_account_id="gw",
    )

    channel = await MessagingChannel.objects.acreate(
        organisation=organisation,
        contact_centre=contact_centre,
        name="Chat",
        channel_type="webchat",
        provider_type="generic_webhook",
        status="active",
        outbound_url=OUT,
        channel_connection=connection,
    )

    return await factories.InteractionFactory.create(
        organisation=organisation,
        contact_centre=contact_centre,
        channel_connection=connection,
        channel=Interaction.Channel.WEBCHAT,
        status=Interaction.Status.ACTIVE,
        started_at=timezone.now(),
        answered_at=timezone.now(),
        customer_ref="user-1",
        from_number="user-1",
        metadata={"messaging_channel_id": str(channel.id)},
    )


async def _says(chat: Interaction, body: str = "", **raw) -> Message:
    return await Message.objects.acreate(
        organisation_id=chat.organisation_id,
        interaction=chat,
        channel_id=chat.metadata["messaging_channel_id"],
        direction=Message.Direction.INBOUND,
        body=body,
        raw=raw,
    )


async def _turn(chat: Interaction, message: Message) -> dict:
    return await AnswerCustomerService().process(
        organisation_id=chat.organisation_id,
        interaction_id=chat.pk,
        turn_key=str(message.pk),
    )


async def _assign(chat, status) -> InteractionAssignment:
    person = await factories.AgentProfileFactory.create(organisation=chat.organisation)
    return await InteractionAssignment.objects.acreate(
        interaction=chat, agent=person, status=status
    )


async def test_it_answers_and_remembers(chat, agent, model, sent):
    model.plan = ["Hello! How can I help?", "We open at 9am."]
    await _turn(chat, await _says(chat, "Hi"))
    result = await _turn(chat, await _says(chat, "When do you open?"))

    assert result == {"action": "replied", "waiting_for_person": False}
    assert sent.bodies == ["Hello! How can I help?", "We open at 9am."]
    first, second = model.seen
    # The instructions and everything already said are sent again unchanged, so
    # the provider charges less for them.
    assert second[: len(first)] == first
    assert "first reply" in first[0]["content"]
    assert second[-1]["content"].startswith("[Sent ")
    said = [(row["role"], without_sent_line(row["content"])) for row in second[1:]]
    assert said == [
        ("user", "Hi"),
        ("assistant", "Hello! How can I help?"),
        ("user", "When do you open?"),
    ]

    assert "switch_language" not in model.tools[0]
    session = await VoiceSession.objects.aget(interaction=chat)
    assert session.voice_agent_version_id == agent.active_version_id


async def test_quick_messages_get_one_reply(chat, agent, model, sent):
    first, second = await _says(chat, "Hi"), await _says(chat, "My card is lost")
    await _turn(chat, first)
    result = await _turn(chat, second)

    assert result["action"] == "replied"
    assert len(sent.bodies) == 1
    assert len(model.seen) == 1
    said = [without_sent_line(row["content"]) for row in model.seen[0][1:]]
    assert said == ["Hi", "My card is lost"]


async def test_a_repeated_turn_sends_once(chat, agent, model, sent):
    message = await _says(chat, "Hi")
    await _turn(chat, message)
    await _turn(chat, message)
    assert len(sent.bodies) == len(model.seen) == 1


async def test_a_retried_turn_does_not_repeat_its_tools(chat, agent, model, sent):
    from apps.tickets.services.types import ticket_types

    kind = (await ticket_types(chat.organisation_id))[0].name
    ticket = {"ticket_type": kind, "subject": "Lost card", "description": "Lost it."}
    model.plan = [("raise_ticket", ticket), RuntimeError("model down")]
    message = await _says(chat, "I lost my card")

    with pytest.raises(RuntimeError):
        await _turn(chat, message)

    assert sent.bodies == []

    model.plan = ["Your ticket is raised."]
    await _turn(chat, message)

    assert await SupportCase.objects.filter(interaction=chat).acount() == 1
    assert sent.bodies == ["Your ticket is raised."]
    # The retry saw the ticket it had already raised.
    assert [row["role"] for row in model.seen[-1][-2:]] == ["assistant", "tool"]
    assert "in digits" in model.seen[-1][-1]["content"]


async def test_protected_tools_stay_hidden_until_verified(chat, agent, model, sent):
    model.plan = [("get_support_case", {"reference": "1"}), "I need to check it's you."]
    await _turn(chat, await _says(chat, "Where is my case?"))
    assert "get_support_case" not in model.tools[0]
    assert "tool_not_available" in model.seen[1][-1]["content"]


@pytest.mark.parametrize(
    ("status", "waiting"),
    [("offered", True), ("accepted", False)],
)
async def test_it_is_silent_when_people_have_it(
    chat, agent, model, sent, status, waiting
):
    await _assign(chat, status)
    result = await _turn(chat, await _says(chat, "Hello?"))
    assert result == {"action": "with_people", "waiting_for_person": waiting}
    assert sent.bodies == model.seen == []


async def test_it_comes_back_when_an_offer_is_not_answered(chat, agent, model, sent):
    offer = await _assign(chat, "timed_out")
    chat.status = Interaction.Status.RINGING
    await chat.asave()
    assert offer.status == "timed_out"
    await _turn(chat, await _says(chat, "Hello?"))
    assert len(sent.bodies) == 1


async def test_a_takeover_while_it_writes_stops_the_reply(chat, agent, model, sent):
    async def takeover():
        await _assign(chat, "accepted")
        return "Too late."

    model.plan = [takeover]
    result = await _turn(chat, await _says(chat, "Hi"))
    assert result["action"] == "with_people"
    assert sent.bodies == []


async def test_handover_with_nobody_free_keeps_helping(
    chat, agent, model, sent, contact_centre
):
    await factories.QueueFactory.create(
        organisation=chat.organisation, contact_centre=contact_centre
    )

    model.plan = [
        ("request_human_handoff", {"reason": "asked"}),
        "Nobody is free now, but I can still help.",
        "Here is more help.",
    ]

    result = await _turn(chat, await _says(chat, "Get me a person"))
    assert result == {"action": "replied", "waiting_for_person": True}
    assert "nobody_free" in model.seen[1][-1]["content"]

    await _turn(chat, await _says(chat, "Ok, what are your hours?"))
    assert sent.bodies[-1] == "Here is more help."

    offered = await OfferToPeopleService().process(
        organisation_id=chat.organisation_id, interaction_id=chat.pk
    )
    assert offered == {"with_people": False}

    # Trying again must not alert people every time.
    assert (
        await OutboxEvent.objects.filter(
            event_type="interaction.handoff_requested"
        ).acount()
        == 1
    )


async def test_reserved_handover_sends_its_message_then_stops(
    chat, agent, model, sent, monkeypatch
):
    from apps.routing.services.escalate import HandoffOutcome

    async def reserve(**kwargs):
        await _assign(chat, "offered")
        return HandoffOutcome(status="AGENT_RESERVED")

    monkeypatch.setattr("apps.voice_agents.tools.request_human_handoff", reserve)
    model.plan = [("request_human_handoff", {}), "A colleague will reply here."]
    result = await _turn(chat, await _says(chat, "A person please"))
    assert result == {"action": "with_people", "waiting_for_person": True}
    assert sent.bodies == ["A colleague will reply here."]


async def test_no_agent_goes_to_people_and_says_so_once(chat, model, sent):
    for body in ("Hi", "Anyone?"):
        result = await _turn(chat, await _says(chat, body))
        assert result == {"action": "with_people", "waiting_for_person": True}

    assert sent.bodies == [people.NOBODY_FREE_TEXT]
    assert model.seen == []


async def test_giving_up_apologises_and_hands_over(chat, agent, sent):
    message = await _says(chat, "Hi")
    result = await GiveUpTurnService().process(
        organisation_id=chat.organisation_id,
        interaction_id=chat.pk,
        turn_key=str(message.pk),
    )

    assert result["action"] == "with_people"
    assert sent.bodies == [people.NOBODY_FREE_TEXT]


async def test_another_organisation_cannot_run_a_turn(chat, agent, model):
    other = await factories.OrganisationFactory.create()
    message = await _says(chat, "Hi")

    with pytest.raises(NotFoundError):
        await AnswerCustomerService().process(
            organisation_id=other.pk, interaction_id=chat.pk, turn_key=str(message.pk)
        )


async def test_a_running_turn_is_not_run_twice(chat, agent, model):
    message = await _says(chat, "Hi")
    await TextAgentTurn.objects.acreate(
        organisation=chat.organisation,
        interaction=chat,
        turn_key=str(message.pk),
        claimed_at=timezone.now(),
    )

    with pytest.raises(ServiceUnavailableError):
        await _turn(chat, message)


# --- Figures ---------------------------------------------------------------


async def test_an_invented_amount_is_rewritten(chat, agent, model, sent):
    model.plan = ["Your balance is ₦48,250.", "I can't see your balance here."]
    await _turn(chat, await _says(chat, "What is my balance?"))
    assert sent.bodies == ["I can't see your balance here."]


async def test_an_amount_invented_twice_is_never_sent(chat, agent, model, sent):
    model.plan = ["It is ₦48,250.", "It is N48,251."]
    await _turn(chat, await _says(chat, "What is my balance?"))
    assert "can't confirm" in sent.bodies[0]


async def test_an_amount_the_customer_gave_is_fine(chat, agent, model, sent):
    model.plan = ["I see you sent ₦5,000 and it hasn't arrived."]
    await _turn(chat, await _says(chat, "I sent 5000 naira"))
    assert len(model.seen) == 1


# --- Credits ---------------------------------------------------------------


async def _used(organisation, credits: int) -> None:
    await WorkspaceUsageCounter.objects.aupdate_or_create(
        organisation=organisation,
        month=current_month(),
        defaults={"text_agent_credits": credits},
    )


async def test_a_reply_uses_the_plan_first(chat, agent, model, sent, organisation):
    await _turn(chat, await _says(chat, "Hi"))
    counter = await WorkspaceUsageCounter.objects.aget(organisation=organisation)
    turn = await TextAgentTurn.objects.aget(interaction=chat)
    assert (counter.text_agent_credits, turn.credits, turn.credits_charged) == (1, 1, 0)
    assert not await CreditLedgerEntry.objects.aexists()


async def test_past_the_plan_it_charges_the_balance(
    chat, agent, model, sent, organisation
):
    await _used(organisation, 15_000)
    await OrgCreditWallet.objects.acreate(organisation=organisation, balance=10)
    await _turn(chat, await _says(chat, "Hi"))
    entry = await CreditLedgerEntry.objects.aget()
    assert (entry.delta, entry.balance_after, entry.reason) == (-1, 9, "ai_messaging")


async def test_with_nothing_left_it_goes_to_people(
    chat, agent, model, sent, organisation
):
    await _used(organisation, 15_000)
    result = await _turn(chat, await _says(chat, "Hi"))
    assert result["action"] == "with_people"
    assert model.seen == []


@pytest.mark.parametrize(("before", "percent"), [(11_999, 80), (14_999, 100)])
async def test_notices_are_sent_once(
    chat, agent, model, sent, organisation, before, percent
):
    await _used(organisation, before)
    await OrgCreditWallet.objects.acreate(organisation=organisation, balance=10)

    for body in ("Hi", "Again"):
        await _turn(chat, await _says(chat, body))

    events = [
        row.payload["percent"]
        async for row in OutboxEvent.objects.filter(
            event_type="billing.ai_messaging_allowance"
        )
    ]

    assert events == [percent]


async def test_billing_shows_what_is_used(chat, organisation):
    from apps.billing.services.operations import GetCreditsService

    service = GetCreditsService(organisation_id=organisation.pk)
    assert (await service.process())["ai_messaging"] == {"used": 0, "included": 15_000}
    await _used(organisation, 120)
    assert (await service.process())["ai_messaging"]["used"] == 120


# --- Voice notes and photos --------------------------------------------------


async def _attach(message: Message, mime: str, size: int = 3) -> None:
    await MessageAsset.objects.acreate(
        organisation_id=message.organisation_id,
        message=message,
        object_key="k",
        mime_type=mime,
        size_bytes=size,
    )


@pytest.fixture
def stored(monkeypatch):
    async def read(key):
        return b"\xff\xd8\xff" + b"abc"

    monkeypatch.setattr(media, "read_object", read)


async def test_a_voice_note_is_answered_and_kept_as_text(
    chat, agent, model, sent, stored, settings
):
    settings.TRANSCRIPTION_API_KEY = "k"
    settings.TRANSCRIPTION_BASE_URL = "https://stt.example/v1"
    sent.router_.post("https://stt.example/v1/audio/transcriptions").mock(
        return_value=httpx.Response(200, json={"text": "Block my card", "duration": 4})
    )
    message = await _says(chat)
    await _attach(message, "audio/ogg; codecs=opus")
    await _turn(chat, message)

    said = without_sent_line(model.seen[0][-1]["content"])
    assert said == "[Voice note] Block my card"
    await message.arefresh_from_db()
    assert message.raw["transcript"]["text"] == "Block my card"
    thread = await conversation_for_desk(
        organisation_id=chat.organisation_id, interaction_id=chat.pk
    )
    assert thread["messages"][0]["transcript"] == "Block my card"


async def test_a_photo_is_shown_to_the_model(chat, agent, model, sent, stored):
    message = await _says(chat, "My receipt")
    await _attach(message, "image/jpeg")
    await _turn(chat, message)
    text, photo = model.seen[0][-1]["content"]
    assert "My receipt" in text["text"]
    assert photo["image_url"]["url"].startswith("data:image/jpeg;base64,")


async def test_a_photo_can_be_asked_about_later(chat, agent, model, sent, stored):
    """Without the photo the agent denies what it correctly said about it."""

    for words in ("First", "Second", "Third"):
        message = await _says(chat, words)
        await _attach(message, "image/jpeg")
        await _turn(chat, message)

    await _turn(chat, await _says(chat, "What did the last one say?"))

    first, second, third = [
        row["content"]
        for row in model.seen[-1]
        if row["role"] == "user" and "[Photo" in str(row["content"])
    ]

    assert "Trust what you said" in first  # only the newest two are shown again

    for content in (second, third):
        assert content[1]["image_url"]["url"].startswith("data:image/jpeg;base64,")


@pytest.mark.parametrize("mime", ["audio/ogg", "application/pdf", "image/jpeg"])
async def test_what_it_cannot_open_it_asks_about(
    chat, agent, model, sent, stored, mime
):
    message = await _says(chat)
    await _attach(message, mime, size=0)
    await _turn(chat, message)
    assert "Ask them to" in str(model.seen[0][-1]["content"])
    assert len(sent.bodies) == 1


async def test_it_waits_for_a_file_still_being_saved(chat, agent, model):
    with pytest.raises(ServiceUnavailableError):
        await _turn(chat, await _says(chat, media_pending=True))


# --- Closing -----------------------------------------------------------------


async def _close(chat, reason="idle") -> dict:
    return await close_conversation(
        organisation_id=chat.organisation_id, interaction_id=chat.pk, reason=reason
    )


async def test_goodbye_then_close_completes_the_conversation(chat, agent, model, sent):
    model.plan = [("end_interaction", {}), "Goodbye!"]
    result = await _turn(chat, await _says(chat, "That's all"))
    assert result["action"] == "ended"
    await chat.arefresh_from_db()
    assert not chat.is_terminal

    assert await _close(chat, "agent_ended") == {"closed": True, "with_people": False}
    await chat.arefresh_from_db()
    session = await VoiceSession.objects.aget(interaction=chat)
    assert chat.status == Interaction.Status.COMPLETED
    assert chat.ai_enrichment_status == "pending"
    assert (session.status, session.termination_reason) == ("ended", "agent_ended")


async def test_a_new_message_stops_the_close(chat, agent, model, sent):
    await _turn(chat, await _says(chat, "Hi"))
    message = await _says(chat, "One more thing")
    assert (await _close(chat))["closed"] is False
    await Message.objects.filter(pk=message.pk).aupdate(
        created_at=timezone.now() - timedelta(hours=25)
    )
    assert (await _close(chat))["closed"] is True


async def test_it_never_closes_a_persons_conversation(chat, agent):
    await _assign(chat, "accepted")
    assert await _close(chat) == {"closed": False, "with_people": True}


async def test_the_transcript_has_everyone(chat, agent, model, sent, monkeypatch):
    stored = {}

    async def put(*, interaction_id, payload):
        stored.update(payload)
        return "key"

    monkeypatch.setattr(
        "apps.interactions.services.transcripts.artifacts.put_transcript_json", put
    )
    await _turn(chat, await _says(chat, "Hi"))

    await Message.objects.acreate(
        organisation=chat.organisation,
        interaction=chat,
        channel_id=chat.metadata["messaging_channel_id"],
        direction="outbound",
        body="Ada here, sorted.",
    )

    await ensure_chat_transcript(chat)
    await ensure_chat_transcript(chat)

    assert stored["lines"] == [
        "user: Hi",
        "assistant: Happy to help.",
        "agent: Ada here, sorted.",
    ]

    assert await CallTranscript.objects.filter(interaction=chat).acount() == 1


# --- Which agent -------------------------------------------------------------


async def test_the_channels_own_agent_wins(chat, agent, organisation, contact_centre):
    from asgiref.sync import sync_to_async

    channel = await MessagingChannel.objects.select_related(
        "organisation", "contact_centre"
    ).aget(pk=chat.metadata["messaging_channel_id"])
    assert (await sync_to_async(answering_agent)(channel)).pk == agent.pk

    chosen = await _agent(organisation, contact_centre)
    channel.voice_agent = chosen
    assert (await sync_to_async(answering_agent)(channel)).pk == chosen.pk

    chosen.status = VoiceAgent.Status.PAUSED
    await chosen.asave()
    assert await sync_to_async(answering_agent)(channel) is None


async def _spoke_before(chat: Interaction, **fields) -> Interaction:
    from apps.interactions.models import InteractionSummary

    earlier = await factories.InteractionFactory.create(
        organisation=chat.organisation,
        contact_centre=chat.contact_centre,
        channel_connection=chat.channel_connection,
        channel=Interaction.Channel.WEBCHAT,
        status=Interaction.Status.COMPLETED,
        customer_ref=chat.customer_ref,
        **fields,
    )

    await InteractionSummary.objects.acreate(
        organisation=chat.organisation,
        interaction=earlier,
        memory_topic="card delivery",
        memory_note="Promised a new card by Friday.",
    )

    return earlier


async def test_it_knows_only_the_topic_before_verification(chat, agent, model, sent):
    await _spoke_before(chat)
    await _turn(chat, await _says(chat, "Hi"))
    assert "card delivery" in model.seen[0][0]["content"]
    assert "Friday" not in model.seen[0][0]["content"]
    assert "recall_past_conversations" not in model.tools[0]


async def test_a_verified_customer_gets_the_note_and_the_look_up(
    chat, agent, model, sent
):
    customer = await factories.CustomerFactory.create(organisation=chat.organisation)
    await _spoke_before(chat, customer=customer)
    await _turn(chat, await _says(chat, "Hi"))
    await VoiceSession.objects.filter(interaction=chat).aupdate(
        verified_customer=customer,
        authentication_status=VoiceSession.AuthenticationStatus.VERIFIED,
    )
    model.plan = [("recall_past_conversations", {}), "It was due on Friday."]
    await _turn(chat, await _says(chat, "What did I ask you before?"))

    assert "Friday" in model.seen[1][0]["content"]
    assert "recall_past_conversations" in model.tools[1]
    assert "Promised a new card by Friday." in model.seen[2][-1]["content"]


async def test_an_agent_can_be_told_not_to_remember(chat, agent, model, sent):
    version = agent.active_version
    version.config = {**version.config, "remember_conversations": False}
    await version.asave()
    await _spoke_before(chat)
    await _turn(chat, await _says(chat, "Hi"))
    assert "card delivery" not in model.seen[0][0]["content"]

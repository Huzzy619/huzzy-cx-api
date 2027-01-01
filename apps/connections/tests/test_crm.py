"""Signing in to a CRM, knowing its people, and adding conversations to it."""

from datetime import timedelta
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlparse

import pytest
from django.test import override_settings
from django.utils import timezone

from apps.common.outside import (
    RefusedError,
    SignInRefusedError,
    UnavailableError,
    UnclearError,
)
from apps.connections.models import CrmConnection, CrmPerson, CrmRecord
from apps.connections.providers.base import PeoplePage, Person, SignIn
from apps.connections.services.conversations import (
    add_to_crm,
    conversation_of,
    due_records,
)
from apps.connections.services.desk import who_is_this
from apps.connections.services.people import read_people
from apps.connections.services.sign_in import current_secret
from apps.customers.models import Customer, CustomerIdentifier
from apps.identity.models import OrganisationMembership
from apps.integrations.models import VaultSecret
from apps.integrations.services.security.vault import store_secret
from apps.interactions.models import Interaction, InteractionSummary
from apps.notifications.models import NotificationInboxItem
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient

pytestmark = [pytest.mark.integration, pytest.mark.django_db]

PHONE = "+2348012345678"
Status = CrmRecord.Status
READY = dict(HUBSPOT_CLIENT_ID="id", HUBSPOT_CLIENT_SECRET="s")


@pytest.fixture
def crm(db, organisation):
    now = timezone.now()
    return CrmConnection.objects.create(
        organisation=organisation,
        provider="hubspot",
        account_id="99",
        account_name="Account 99",
        vault_secret_ref=store_secret(
            organisation=organisation, payload={"access_token": "t"}
        ),
        token_expires_at=now + timedelta(hours=1),
        log_from=now - timedelta(hours=1),
        read_to=now,
        everyone_read_at=now,
    )


@pytest.fixture
def hubspot():
    provider = AsyncMock()
    provider.is_ready = lambda: True
    provider.find_conversation.return_value = ""
    provider.add_conversation.return_value = "55"
    providers = {"hubspot": provider}
    with (
        patch("apps.connections.services.people.PROVIDERS", providers),
        patch("apps.connections.services.conversations.PROVIDERS", providers),
        patch("apps.connections.services.sign_in.PROVIDERS", providers),
    ):
        yield provider


@pytest.fixture
def ada(crm):
    return CrmPerson.objects.create(
        organisation_id=crm.organisation_id,
        connection=crm,
        outside_id="7",
        name="Ada Obi",
        phones=[PHONE],
        owner_name="Tunde Bello",
        url="https://app.hubspot.com/contacts/99/record/0-1/7",
    )


@pytest.fixture
def call(db, organisation):
    ended = timezone.now() - timedelta(minutes=1)
    return factories.InteractionFactory(
        organisation=organisation,
        channel="voice",
        direction="inbound",
        from_number=PHONE,
        status="completed",
        answered_at=ended - timedelta(seconds=90),
        ended_at=ended,
        ai_enrichment_status="completed",
    )


async def _send_due() -> CrmRecord:
    for record_id in await due_records():
        await add_to_crm(record_id)
    return await CrmRecord.objects.select_related("person").aget()


# --- Adding conversations -------------------------------------------------------


async def test_a_finished_call_is_added_once(crm, hubspot, ada, call):
    record = await _send_due()
    assert (record.status, record.outside_id) == (Status.SENT, "55")
    assert hubspot.add_conversation.await_args.kwargs["person_id"] == "7"
    # Someone the CRM knew is now a Kora customer too.
    assert (await Customer.objects.aget()).display_name == "Ada Obi"
    assert await due_records() == []
    assert await add_to_crm(record.pk) == "not_due"
    assert hubspot.add_conversation.await_count == 1


@pytest.mark.parametrize(
    "changes",
    [
        {"is_simulation": True},
        {"channel": "webchat"},
        {"status": "active"},
        {"answered_at": None, "ended_at": timezone.now() - timedelta(hours=2)},
        {"ai_enrichment_status": "pending"},
    ],
    ids=["test call", "no number", "still talking", "before", "summary coming"],
)
async def test_what_is_not_added(crm, hubspot, ada, call, changes):
    await Interaction.objects.filter(pk=call.pk).aupdate(**changes)
    assert await due_records() == []


async def test_nothing_is_added_when_switched_off_or_still_reading(crm, ada, call):
    await CrmConnection.objects.aupdate(log_conversations=False)
    assert await due_records() == []
    await CrmConnection.objects.aupdate(log_conversations=True, read_to=None)
    assert await due_records() == []


async def test_what_the_crm_shows(call):
    await InteractionSummary.objects.acreate(
        organisation_id=call.organisation_id,
        interaction=call,
        executive_summary="Card is late. Her PIN is 4321.",
    )

    shown = await conversation_of(call)
    assert shown.body.startswith("Card is late.")
    assert "4321" not in shown.body
    assert shown.link in shown.body
    assert (shown.title, shown.seconds) == ("Incoming call", 90)


async def test_someone_not_in_the_crm(crm, hubspot, call):
    assert (await _send_due()).status == Status.NOBODY
    hubspot.add_person.assert_not_called()


async def test_new_people_are_added_when_the_business_wants(crm, hubspot, call):
    await CrmConnection.objects.aupdate(add_new_people=True)
    hubspot.add_person.return_value = Person(outside_id="8", phones=[PHONE])
    record = await _send_due()
    assert record.status == Status.SENT
    assert record.person.outside_id == "8"


async def test_a_person_chooses_when_a_number_is_shared(crm, hubspot, ada, call):
    other = await CrmPerson.objects.acreate(
        organisation_id=crm.organisation_id,
        connection=crm,
        outside_id="8",
        name="Bola",
        phones=[PHONE],
    )

    record = await _send_due()
    assert record.status == Status.SEVERAL

    owner = await _member(crm.organisation)
    [row] = (await owner("GET", "/conversations?needs_you=true")).json()
    assert [choice["name"] for choice in row["choices"]] == ["Ada Obi", "Bola"]

    with patch("workers.connection_tasks.add_conversation.delay") as queued:
        done = await owner(
            "POST",
            f"/conversations/{record.pk}/try-again",
            json={"person_id": str(other.pk)},
        )

    assert done.status_code == 204, done.content
    queued.assert_called_once()
    assert await add_to_crm(record.pk) == Status.SENT
    assert hubspot.add_conversation.await_args.kwargs["person_id"] == "8"


async def test_the_same_person_saved_twice_is_one_person(crm, hubspot, ada, call):
    await CrmPerson.objects.acreate(
        organisation_id=crm.organisation_id,
        connection=crm,
        outside_id="8",
        name="ADA OBI",
        phones=[PHONE],
    )
    assert (await _send_due()).status == Status.SENT


async def test_a_lost_answer_is_looked_for_before_sending_again(
    crm, hubspot, ada, call
):
    hubspot.add_conversation.side_effect = UnclearError("No answer.")
    record = await _send_due()
    assert (record.status, record.maybe_sent) == (Status.SENDING, True)
    assert await due_records() == []

    await CrmRecord.objects.aupdate(next_attempt_at=timezone.now())
    hubspot.find_conversation.return_value = "55"
    assert (await _send_due()).outside_id == "55"
    assert hubspot.add_conversation.await_count == 1


async def test_a_busy_crm_is_tried_again_later(crm, hubspot, ada, call):
    hubspot.add_conversation.side_effect = UnavailableError("Busy.", retry_after=600)
    record = await _send_due()
    assert (record.status, record.maybe_sent) == (Status.SENDING, False)
    assert record.next_attempt_at > timezone.now() + timedelta(seconds=500)


async def test_a_refusal_needs_somebody(crm, hubspot, ada, call):
    hubspot.add_conversation.side_effect = RefusedError("Not accepted.")
    record = await _send_due()
    assert (record.status, record.error) == (Status.FAILED, "Not accepted.")


async def test_a_refused_sign_in_waits_and_tells_people_once(crm, hubspot, ada, call):
    await _member(crm.organisation)
    hubspot.add_conversation.side_effect = SignInRefusedError("Refused.")

    with patch("apps.notifications.services.managers.deliver_notification"):
        record = await _send_due()
        await read_people(crm.pk)

    await crm.arefresh_from_db()
    assert crm.status == CrmConnection.Status.ERROR
    assert record.status == Status.SENDING
    assert await NotificationInboxItem.objects.acount() == 1
    assert await due_records() == []
    # Signing in again lets it through.
    await CrmConnection.objects.aupdate(status=CrmConnection.Status.CONNECTED)
    hubspot.add_conversation.side_effect = None
    assert (await _send_due()).status == Status.SENT


# --- Knowing people ---------------------------------------------------------------


async def test_a_full_read_adds_changes_and_drops_people(crm, hubspot, ada):
    await CrmConnection.objects.aupdate(everyone_read_at=None)
    gone = await CrmPerson.objects.acreate(
        organisation_id=crm.organisation_id, connection=crm, outside_id="old"
    )
    await CrmPerson.objects.aupdate(updated_at=timezone.now() - timedelta(days=2))
    hubspot.people.side_effect = [
        PeoplePage([Person("7", name="Ada Bello", phones=["08012345678"])], "next"),
        PeoplePage([Person("8", name="Chidi", phones=["not a number"])]),
    ]
    assert await read_people(crm.pk) == "done"
    assert hubspot.people.await_args_list[1].kwargs["cursor"] == "next"
    people = {p.outside_id: p async for p in CrmPerson.objects.all()}
    assert set(people) == {"7", "8"}
    # The same entry, so what it is linked to stays.
    assert people["7"].pk == ada.pk
    assert (people["7"].name, people["7"].phones) == ("Ada Bello", [PHONE])
    assert people["8"].phones == []
    assert not await CrmPerson.objects.filter(pk=gone.pk).aexists()


async def test_later_reads_ask_only_for_changes_and_drop_nobody(crm, hubspot, ada):
    hubspot.people.return_value = PeoplePage([])
    assert await read_people(crm.pk) == "done"
    assert hubspot.people.await_args.kwargs["since"] < crm.read_to
    assert await CrmPerson.objects.acount() == 1


async def test_a_read_carries_on_where_it_stopped(crm, hubspot):
    hubspot.people.side_effect = [
        PeoplePage([], "two"),
        UnavailableError("Busy."),
        PeoplePage([]),
    ]

    assert await read_people(crm.pk) == "later"
    assert await read_people(crm.pk) == "done"
    assert hubspot.people.await_args.kwargs["cursor"] == "two"


async def test_the_desk_sees_who_a_number_belongs_to(crm, ada, call):
    seen = await who_is_this(call)
    assert (seen["name"], seen["sure"]) == ("Ada Obi", False)
    assert (seen["owner_name"], seen["crm"]) == ("Tunde Bello", "HubSpot")


# --- Signing in ---------------------------------------------------------------------


async def test_the_sign_in_is_renewed_before_it_runs_out(crm, hubspot):
    await CrmConnection.objects.aupdate(token_expires_at=timezone.now())
    hubspot.renew.return_value = SignIn(
        secret={"access_token": "new"}, expires_at=timezone.now() + timedelta(hours=1)
    )
    assert (await current_secret(crm.pk))["access_token"] == "new"
    assert (await current_secret(crm.pk))["access_token"] == "new"
    assert hubspot.renew.await_count == 1
    # The old one isn't left behind.
    assert await VaultSecret.objects.acount() == 1


async def _member(organisation, role=OrganisationMembership.Role.OWNER):
    user = await factories.UserFactory.create()
    membership = await factories.MembershipFactory.create(
        organisation=organisation, user=user, role=role
    )

    async def ask(method, path="", **params):
        return await AuthenticatedTestAsyncClient().request(
            method,
            f"/api/v1/{organisation.id}/crm{path}",
            user_id=user.pk,
            organisation_id=organisation.id,
            role=role,
            membership_id=membership.pk,
            **params,
        )

    return ask


@pytest.fixture
def signed_in():
    result = SignIn(
        secret={"access_token": "t", "refresh_token": "r"},
        expires_at=timezone.now() + timedelta(hours=1),
        account_id="99",
        account_name="Account 99",
    )
    with (
        override_settings(**READY),
        patch(
            "apps.connections.providers.hubspot.HubSpot.finish_sign_in",
            AsyncMock(return_value=result),
        ),
        patch("workers.connection_tasks.read_people.delay") as read,
    ):
        yield read


async def _state(member) -> str:
    started = await member("POST", "/sign-in/hubspot")
    assert started.status_code == 200, started.content
    return parse_qs(urlparse(started.json()["url"]).query)["state"][0]


async def test_connecting(organisation, signed_in):
    owner = await _member(organisation)
    answer = {"state": await _state(owner), "code": "c"}
    done = await owner("POST", "/sign-in", json=answer)
    assert done.status_code == 200, done.content
    crm = done.json()["crm"]
    assert (crm["status"], crm["still_reading"]) == ("connected", True)
    assert (crm["log_conversations"], crm["add_new_people"]) == (True, False)
    signed_in.assert_called_once()
    # The same answer can't be used twice.
    assert (await owner("POST", "/sign-in", json=answer)).status_code == 400


async def test_only_whoever_started_can_finish(organisation, signed_in):
    state = await _state(await _member(organisation))
    someone_else = await _member(organisation)
    other_workspace = await _member(await factories.OrganisationFactory.create())
    for member in (someone_else, other_workspace):
        refused = await member("POST", "/sign-in", json={"state": state, "code": "c"})
        assert refused.status_code == 400

    assert not await CrmConnection.objects.aexists()


async def test_changing_your_mind_connects_nothing(organisation, signed_in):
    owner = await _member(organisation)
    answer = {"state": await _state(owner), "error": "access_denied"}
    refused = await owner("POST", "/sign-in", json=answer)
    assert "cancelled" in refused.content.decode()


async def test_a_crm_kora_is_not_registered_with(organisation):
    owner = await _member(organisation)
    assert (await owner("GET")).json() == {"crm": None, "ready": []}
    assert (await owner("POST", "/sign-in/zoho")).status_code == 400


async def test_switching_on_later_leaves_earlier_conversations_out(
    organisation, crm, ada, call
):
    owner = await _member(organisation)
    await owner("PATCH", json={"log_conversations": False})
    on = await owner("PATCH", json={"log_conversations": True})
    assert on.json()["crm"]["log_conversations"] is True
    assert await due_records() == []


async def test_disconnecting_keeps_customers(organisation, crm, ada):
    customer = await factories.CustomerFactory.create(organisation=organisation)
    await CustomerIdentifier.objects.acreate(
        organisation=organisation,
        customer=customer,
        identifier_type="phone",
        normalized_value=PHONE,
    )

    owner = await _member(organisation)
    assert (await owner("DELETE")).status_code == 204
    assert not await CrmPerson.objects.aexists()
    assert not await VaultSecret.objects.aexists()
    assert await Customer.objects.filter(pk=customer.pk).aexists()


async def test_an_agent_cannot_connect_or_disconnect(organisation, crm):
    agent = await _member(organisation, OrganisationMembership.Role.AGENT)
    assert (await agent("DELETE")).status_code == 403
    assert (await agent("POST", "/sign-in/hubspot")).status_code == 403
    # It lists whole phone numbers.
    assert (await agent("GET", "/conversations")).status_code == 403

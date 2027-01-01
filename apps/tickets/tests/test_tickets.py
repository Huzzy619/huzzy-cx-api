"""Raising a ticket, sending it once, and connecting a help desk."""

from datetime import timedelta
from unittest.mock import patch

import httpx
import pytest
import respx
from django.core.cache import cache
from django.utils import timezone

from apps.common.exceptions import ValidationError
from apps.identity.models import OrganisationMembership
from apps.integrations.models import IntegrationSource, SupportCase, ToolDefinition
from apps.notifications.models import NotificationInboxItem
from apps.tickets.models import HelpDeskConnection, TicketType
from apps.tickets.services import delivery
from apps.tickets.services.privacy import remove_secrets
from apps.tickets.services.raising import NewTicket, raise_ticket
from apps.tickets.services.types import ticket_types
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient

pytestmark = [pytest.mark.integration, pytest.mark.django_db]

DESK = "https://acme.freshdesk.com/api/v2"
Role = OrganisationMembership.Role
Delivery = SupportCase.Delivery


async def _member(organisation, role=Role.OWNER):
    user = await factories.UserFactory.create()
    membership = await factories.MembershipFactory.create(
        organisation=organisation, user=user, role=role
    )
    client = AuthenticatedTestAsyncClient()

    async def call(method: str, path: str, **params):
        return await client.request(
            method,
            f"/api/v1/{organisation.id}{path}",
            user_id=user.pk,
            organisation_id=organisation.id,
            role=role,
            membership_id=membership.pk,
            **params,
        )

    call.user = user

    return call


async def _freshdesk(organisation, status="connected"):
    return await HelpDeskConnection.objects.acreate(
        organisation=organisation,
        provider="freshdesk",
        account="acme.freshdesk.com",
        status=status,
    )


async def _raise(organisation, *, by=None, **changes):
    kind = (await ticket_types(organisation.pk))[0]
    values = {
        "organisation_id": organisation.pk,
        "ticket_type_id": kind.pk,
        "subject": "Card not received",
        "description": "Ordered two weeks ago.",
        "contact": {"name": "Ada", "phone": "+2348030000001"},
        "raised_by_id": by,
        **changes,
    }

    raised = await raise_ticket(NewTicket(**values))
    await raised.ticket.arefresh_from_db()

    return raised


async def _due_now(ticket):
    await SupportCase.objects.filter(pk=ticket.pk).aupdate(next_attempt_at=None)


# --- Raising ----------------------------------------------------------------------


async def test_without_a_help_desk_the_ticket_is_kept_with_a_reference(organisation):
    ticket = (await _raise(organisation)).ticket
    assert ticket.delivery_status == Delivery.KEPT
    assert ticket.reference.isdigit() and len(ticket.reference) == 6


@respx.mock
async def test_a_ticket_reaches_freshdesk_with_a_private_note(
    organisation, interaction
):
    await _freshdesk(organisation)
    create = respx.post(f"{DESK}/tickets").mock(
        return_value=httpx.Response(201, json={"id": 90412})
    )
    note = respx.post(f"{DESK}/tickets/90412/notes").mock(
        return_value=httpx.Response(201, json={"id": 1})
    )
    ticket = (await _raise(organisation, interaction_id=interaction.pk)).ticket

    assert ticket.delivery_status == Delivery.SENT
    assert ticket.external_reference == "90412"
    assert ticket.external_url == "https://acme.freshdesk.com/a/tickets/90412"
    sent = create.calls.last.request.content.decode()
    assert ticket.reference in sent and "+2348030000001" in sent
    # The conversation link is for the team, never for the customer.
    assert "/app/interactions/" not in sent
    private = note.calls.last.request.content.decode()
    assert f"/app/interactions/{interaction.pk}" in private
    assert '"private":true' in private.replace(" ", "")


async def test_the_ai_raises_one_ticket_per_type_and_three_at_most(
    organisation, interaction
):
    first = await _raise(organisation, interaction_id=interaction.pk)
    again = await _raise(organisation, interaction_id=interaction.pk, subject="Other")
    assert again.is_new is False
    assert again.ticket.pk == first.ticket.pk

    await TicketType.objects.acreate(organisation=organisation, name="Fourth")
    kinds = await ticket_types(organisation.pk)
    for kind in kinds[1:3]:
        await _raise(
            organisation, interaction_id=interaction.pk, ticket_type_id=kind.pk
        )

    with pytest.raises(ValidationError):
        await _raise(
            organisation, interaction_id=interaction.pk, ticket_type_id=kinds[3].pk
        )


async def test_a_double_click_saves_one_ticket(organisation):
    user = await factories.UserFactory.create()
    first = await _raise(organisation, by=user.pk)
    second = await _raise(organisation, by=user.pk)
    other = await _raise(organisation, by=user.pk, subject="Something else")
    assert second.ticket.pk == first.ticket.pk
    assert other.ticket.pk != first.ticket.pk


async def test_a_simulated_conversation_never_sends(organisation, interaction):
    await _freshdesk(organisation)
    interaction.is_simulation = True
    await interaction.asave()
    ticket = (await _raise(organisation, interaction_id=interaction.pk)).ticket
    assert ticket.delivery_status == Delivery.KEPT


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Card 4242 4242 4242 4242 failed", "Card [removed] failed"),
        ("my PIN is 1234 ok", "my PIN is [removed] ok"),
        ("OTP: 482 157", "OTP: [removed]"),
        ("Order 1798257562973 is late", "Order 1798257562973 is late"),
        ("Account 0123456789, paid 45000", "Account 0123456789, paid 45000"),
        ("Call +2348030000001", "Call +2348030000001"),
    ],
)
def test_secrets_are_removed(text, expected):
    assert remove_secrets(text) == expected


# --- When the help desk misbehaves ---------------------------------------------------


@respx.mock
async def test_a_lost_answer_is_looked_up_and_not_sent_twice(organisation):
    await _freshdesk(organisation)
    create = respx.post(f"{DESK}/tickets").mock(side_effect=httpx.ReadTimeout("slow"))
    ticket = (await _raise(organisation)).ticket
    assert ticket.delivery_status == Delivery.SENDING
    assert ticket.maybe_sent is True

    respx.get(f"{DESK}/tickets").mock(
        return_value=httpx.Response(
            200, json=[{"id": 7, "subject": f"Card [Kora {ticket.reference}]"}]
        )
    )

    await _due_now(ticket)
    assert await delivery.deliver_ticket(ticket.pk) == Delivery.SENT
    await ticket.arefresh_from_db()
    assert ticket.external_reference == "7"
    assert create.call_count == 1


@respx.mock
async def test_a_lost_answer_is_sent_again_when_the_ticket_is_not_there(organisation):
    await _freshdesk(organisation)
    respx.post(f"{DESK}/tickets/8/notes").mock(return_value=httpx.Response(201))
    create = respx.post(f"{DESK}/tickets").mock(
        side_effect=[httpx.Response(500), httpx.Response(201, json={"id": 8})]
    )
    respx.get(f"{DESK}/tickets").mock(return_value=httpx.Response(200, json=[]))
    ticket = (await _raise(organisation)).ticket
    await _due_now(ticket)
    assert await delivery.deliver_ticket(ticket.pk) == Delivery.SENT
    assert create.call_count == 2


@respx.mock
async def test_a_refused_ticket_says_why_and_can_be_sent_again(organisation):
    await _freshdesk(organisation)
    refusal = {"errors": [{"field": "cf_store", "code": "missing_field"}]}
    respx.post(f"{DESK}/tickets").mock(return_value=httpx.Response(400, json=refusal))
    ticket = (await _raise(organisation)).ticket
    assert ticket.delivery_status == Delivery.FAILED
    assert "cf store" in ticket.delivery_error

    respx.post(f"{DESK}/tickets/3/notes").mock(return_value=httpx.Response(201))
    respx.post(f"{DESK}/tickets").mock(return_value=httpx.Response(201, json={"id": 3}))
    call = await _member(organisation, Role.AGENT)
    response = await call("POST", f"/tickets/{ticket.pk}/send")
    assert response.status_code == 200, response.content
    assert response.json()["delivery_status"] == "sent"


@respx.mock
async def test_a_broken_key_holds_tickets_and_tells_owners_once(organisation):
    call = await _member(organisation)
    connection = await _freshdesk(organisation)
    respx.post(f"{DESK}/tickets").mock(return_value=httpx.Response(401))
    first = (await _raise(organisation)).ticket
    second = (await _raise(organisation, subject="Another")).ticket
    assert {first.delivery_status, second.delivery_status} == {Delivery.SENDING}
    await connection.arefresh_from_db()
    assert connection.status == "error"
    notices = NotificationInboxItem.objects.filter(user=call.user)
    assert await notices.acount() == 1

    # A new key sends everything that was waiting.
    respx.get(f"{DESK}/agents/me").mock(return_value=httpx.Response(200, json={}))
    respx.post(url__regex=r".*/notes$").mock(return_value=httpx.Response(201))
    respx.post(f"{DESK}/tickets").mock(return_value=httpx.Response(201, json={"id": 5}))

    saved = await call(
        "PUT",
        "/help-desk",
        json={"provider": "freshdesk", "account": "acme", "api_key": "new-key"},
    )

    assert saved.status_code == 200, saved.content
    assert saved.json()["status"] == "connected"
    await first.arefresh_from_db()
    await second.arefresh_from_db()
    assert {first.delivery_status, second.delivery_status} == {Delivery.SENT}


@respx.mock
async def test_a_busy_help_desk_is_tried_again_later(organisation):
    await _freshdesk(organisation)
    respx.post(f"{DESK}/tickets").mock(
        return_value=httpx.Response(429, headers={"Retry-After": "300"})
    )
    ticket = (await _raise(organisation)).ticket
    assert ticket.delivery_status == Delivery.SENDING
    assert ticket.maybe_sent is False
    assert ticket.next_attempt_at > timezone.now() + timedelta(seconds=250)


@respx.mock
async def test_a_claimed_ticket_is_not_sent_by_a_second_worker(organisation):
    ticket = (await _raise(organisation)).ticket
    await _freshdesk(organisation)
    await SupportCase.objects.filter(pk=ticket.pk).aupdate(
        delivery_status=Delivery.SENDING,
        claimed_until=timezone.now() + timedelta(minutes=1),
    )
    assert await delivery.deliver_ticket(ticket.pk) == "not_due"


# --- Connecting -----------------------------------------------------------------------


@respx.mock
async def test_freshdesk_is_used_only_after_a_test_ticket(organisation):
    await cache.aclear()
    call = await _member(organisation)
    respx.get(f"{DESK}/agents/me").mock(return_value=httpx.Response(200, json={}))
    body = {"provider": "freshdesk", "account": "https://acme.freshdesk.com/a/"}
    saved = await call("PUT", "/help-desk", json={**body, "api_key": "k-secret"})
    assert saved.status_code == 200, saved.content
    assert saved.json()["status"] == "draft"
    assert "k-secret" not in saved.content.decode()
    assert (await _raise(organisation)).ticket.delivery_status == Delivery.KEPT

    respx.post(f"{DESK}/tickets").mock(return_value=httpx.Response(201, json={"id": 1}))
    tested = await call("POST", "/help-desk/test")
    assert tested.status_code == 200, tested.content
    assert tested.json()["help_desk"]["status"] == "connected"
    assert tested.json()["number"] == "1"


@respx.mock
async def test_a_wrong_key_is_not_saved(organisation):
    call = await _member(organisation)
    respx.get(f"{DESK}/agents/me").mock(return_value=httpx.Response(401))

    response = await call(
        "PUT",
        "/help-desk",
        json={"provider": "freshdesk", "account": "acme", "api_key": "bad"},
    )

    assert response.status_code == 400
    assert not await HelpDeskConnection.objects.aexists()


async def test_the_saved_key_is_never_sent_to_another_address(organisation):
    call = await _member(organisation)
    connection = await _freshdesk(organisation)
    connection.vault_secret_ref = "vault://saved"
    await connection.asave()
    response = await call(
        "PUT", "/help-desk", json={"provider": "freshdesk", "account": "other"}
    )
    assert response.status_code == 400


@pytest.mark.parametrize(
    "address", ["acme.example.com", "acme.freshdesk.com.evil.io", ""]
)
async def test_only_freshdesk_addresses_are_accepted(organisation, address):
    call = await _member(organisation)
    response = await call(
        "PUT",
        "/help-desk",
        json={"provider": "freshdesk", "account": address, "api_key": "k"},
    )

    assert response.status_code == 400


async def test_email_needs_the_code_from_the_test_ticket(organisation):
    await cache.aclear()
    call = await _member(organisation)
    body = {"provider": "email", "account": "support@acme.test"}
    await call("PUT", "/help-desk", json=body)

    with (
        patch("apps.tickets.services.connecting.secrets.randbelow", return_value=7),
        patch(
            "apps.notifications.messaging.email.handlers.base_sender."
            "BaseEmailSender.asend_email",
            return_value="msg-1",
        ) as send,
    ):
        tested = await call("POST", "/help-desk/test")

    assert tested.status_code == 200, tested.content
    assert tested.json()["needs_code"] is True
    assert "777777" in send.call_args.kwargs["context"]["body"]
    assert tested.json()["help_desk"]["status"] == "draft"

    assert (
        await call("POST", "/help-desk/confirm", json={"code": "1"})
    ).status_code == 400
    done = await call("POST", "/help-desk/confirm", json={"code": "777 777"})
    assert done.json()["status"] == "connected"


async def test_email_code_stops_after_too_many_tries(organisation):
    await cache.aclear()
    call = await _member(organisation)
    await call(
        "PUT", "/help-desk", json={"provider": "email", "account": "a@acme.test"}
    )

    with (
        patch("apps.tickets.services.connecting.secrets.randbelow", return_value=7),
        patch(
            "apps.notifications.messaging.email.handlers.base_sender."
            "BaseEmailSender.asend_email",
            return_value="msg-1",
        ),
    ):
        await call("POST", "/help-desk/test")

    for _ in range(6):
        await call("POST", "/help-desk/confirm", json={"code": "000000"})

    late = await call("POST", "/help-desk/confirm", json={"code": "777777"})
    assert late.status_code == 400


async def _own_system(organisation, field_map):
    source = await IntegrationSource.objects.acreate(
        organisation=organisation,
        name="Helpline",
        source_type="openapi",
        base_url="https://93.184.216.34",
        status="connected",
    )

    tool = await ToolDefinition.objects.acreate(
        organisation=organisation,
        source=source,
        name="createIssue",
        http_method="POST",
        http_path="/issues",
        action_tier="write",
        status="enabled",
        input_schema={
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "link": {"type": "string"},
                "team": {"type": "integer"},
            },
            "required": ["title"],
        },
    )

    await HelpDeskConnection.objects.acreate(
        organisation=organisation,
        provider="own_system",
        account="Helpline",
        tool=tool,
        field_map=field_map,
        status="connected",
    )


MAP = {
    "title": {"from": "subject"},
    "link": {"from": "conversation_url"},
    "team": {"value": "4"},
}


@respx.mock
async def test_your_own_system_gets_its_own_field_names(organisation, interaction):
    await _own_system(organisation, MAP)
    create = respx.post("https://93.184.216.34/issues").mock(
        return_value=httpx.Response(201, json={"issue": {"id": 55}})
    )
    ticket = (await _raise(organisation, interaction_id=interaction.pk)).ticket
    assert ticket.delivery_status == Delivery.SENT, ticket.delivery_error
    assert ticket.external_reference == "55"
    request = create.calls.last.request
    body = request.content.decode()
    assert '"title":"Card not received"' in body.replace('": "', '":"')
    assert str(interaction.pk) in body and '"team":4' in body.replace(": ", ":")
    assert request.headers["Idempotency-Key"] == f"kora-{ticket.reference}"


@respx.mock
async def test_an_unclear_send_to_your_own_system_waits_for_a_person(organisation):
    await _own_system(organisation, MAP)
    create = respx.post("https://93.184.216.34/issues").mock(
        side_effect=httpx.ReadTimeout("slow")
    )
    ticket = (await _raise(organisation)).ticket
    assert ticket.delivery_status == Delivery.CHECK
    assert await delivery.deliver_ticket(ticket.pk) == "not_due"
    assert create.call_count == 1

    call = await _member(organisation, Role.AGENT)
    done = await call("POST", f"/tickets/{ticket.pk}/arrived", json={"number": "88"})
    assert done.json()["delivery_status"] == "sent"
    assert done.json()["external_reference"] == "88"


async def test_every_required_field_must_be_filled(organisation):
    await _own_system(organisation, MAP)
    call = await _member(organisation)
    tool = (await call("GET", "/help-desk/tools")).json()[0]
    response = await call(
        "PUT",
        "/help-desk",
        json={
            "provider": "own_system",
            "tool_id": tool["id"],
            "field_map": {"link": {"from": "description"}},
        },
    )

    assert response.status_code == 400
    assert "title" in response.content.decode()


async def test_disconnecting_keeps_the_waiting_tickets(organisation):
    call = await _member(organisation)
    await _freshdesk(organisation, status="error")
    ticket = (await _raise(organisation)).ticket
    assert ticket.delivery_status == Delivery.SENDING
    assert (await call("DELETE", "/help-desk")).status_code == 204
    await ticket.arefresh_from_db()
    assert ticket.delivery_status == Delivery.KEPT


# --- Who can do what ------------------------------------------------------------------


async def test_agents_raise_tickets_but_do_not_change_the_connection(organisation):
    call = await _member(organisation, Role.AGENT)
    kinds = (await call("GET", "/ticket-types")).json()
    assert [row["name"] for row in kinds] == [
        "Complaint",
        "Request",
        "Technical problem",
    ]

    raised = await call(
        "POST",
        "/tickets",
        json={
            "ticket_type_id": kinds[0]["id"],
            "subject": "Late delivery",
            "description": "Parcel is a week late.",
        },
    )

    assert raised.status_code == 201, raised.content
    assert raised.json()["raised_by"] == call.user.full_name

    for method, path, body in (
        ("PUT", "/help-desk", {"provider": "email", "account": "a@acme.test"}),
        ("DELETE", "/help-desk", None),
        ("POST", "/help-desk/test", None),
        ("POST", "/ticket-types", {"name": "New"}),
    ):
        response = await call(method, path, **({"json": body} if body else {}))
        assert response.status_code == 403, (method, path)


async def test_tickets_stay_inside_their_organisation(organisation):
    ticket = (await _raise(organisation)).ticket
    other = await factories.OrganisationFactory.create()
    call = await _member(other)
    assert (await call("GET", "/tickets")).json()["items"] == []
    assert (await call("POST", f"/tickets/{ticket.pk}/send")).status_code == 404
    kind = (await ticket_types(organisation.pk))[0]
    stolen = await call(
        "POST",
        "/tickets",
        json={"ticket_type_id": str(kind.pk), "subject": "x", "description": "y"},
    )

    assert stolen.status_code == 404


async def test_ticket_types_can_be_changed_but_not_emptied(organisation):
    call = await _member(organisation)
    added = await call(
        "POST", "/ticket-types", json={"name": "Refund", "questions": ["Why?", " "]}
    )
    assert added.status_code == 201, added.content
    assert added.json()["questions"] == ["Why?"]
    again = await call("POST", "/ticket-types", json={"name": "Refund"})
    assert again.status_code == 400
    statuses = [
        (await call("DELETE", f"/ticket-types/{row['id']}")).status_code
        for row in (await call("GET", "/ticket-types")).json()
    ]
    assert statuses == [204, 204, 204, 400]


# --- The voice agent ---------------------------------------------------------------


async def test_the_voice_ability_lists_the_businesses_own_types(organisation):
    from apps.voice_agents.services.testing.text_tools import load_toolbox

    toolbox = await load_toolbox(
        organisation_id=organisation.pk, config={"tools": ["raise_ticket"]}
    )
    spec = toolbox.specs()[0]["function"]
    assert spec["parameters"]["properties"]["ticket_type"]["enum"][0] == "Complaint"
    assert "When did it happen?" in spec["description"]

    result = await toolbox.call("raise_ticket", {"subject": "x"})
    assert result["simulated"] is True
    assert not await SupportCase.objects.aexists()


async def test_a_call_raises_a_ticket_and_hears_our_reference(
    organisation, interaction
):
    from types import SimpleNamespace

    from apps.voice_agents.services.tools.ticket_tool import raise_from_call

    session = SimpleNamespace(
        organisation_id=organisation.pk,
        interaction_id=interaction.pk,
        interaction=interaction,
    )

    payload = {
        "ticket_type": "complaint",
        "subject": "Rude service",
        "description": "Branch staff were rude.",
        "answers": [{"question": "When did it happen?", "answer": "Monday"}],
    }

    first = await raise_from_call(session=session, payload=payload)
    again = await raise_from_call(session=session, payload=payload)
    assert first["status"] == "raised"
    assert again["status"] == "already_raised"
    assert again["reference"] == first["reference"]
    ticket = await SupportCase.objects.aget()
    assert ticket.created_via == "voice"
    assert ticket.answers[0]["answer"] == "Monday"

    wrong = await raise_from_call(
        session=session, payload={**payload, "ticket_type": "Nope"}
    )
    assert wrong["status"] == "not_raised"

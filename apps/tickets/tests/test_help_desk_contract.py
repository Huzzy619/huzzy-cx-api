"""What every help desk must do, whichever one it is.

To add a web-based help desk, write its provider and add one ``Desk`` below. The
same tests then prove it treats each answer the way ticket sending relies on.
"""

from dataclasses import dataclass, field
from datetime import timedelta

import httpx
import pytest
import respx
from django.utils import timezone

from apps.common.exceptions import ValidationError
from apps.tickets.models import HelpDeskConnection
from apps.tickets.providers import followed_providers, provider_class, provider_with
from apps.tickets.providers.api import ApiHelpDeskProvider
from apps.tickets.providers.base import (
    HelpDeskProvider,
    OutgoingTicket,
    RefusedError,
    SignInRefusedError,
    TicketStatus,
    UnavailableError,
    UnclearError,
)

pytestmark = [pytest.mark.integration, pytest.mark.django_db]


@dataclass(frozen=True)
class Desk:
    provider: str
    account: str
    api: str
    # What it answers when a ticket is created.
    created: dict
    number: str
    # Where one ticket and the ticket list are read.
    ticket_path: str
    list_path: str
    # Its own statuses, and what each means in Kora.
    statuses: dict = field(default_factory=dict)
    bad_accounts: tuple[str, ...] = ()

    def row(self, status, number=None) -> dict:
        return {
            "id": int(number or self.number),
            "status": status,
            "updated_at": "2026-12-26T10:00:00Z",
        }


DESKS = [
    Desk(
        provider="freshdesk",
        account="acme.freshdesk.com",
        api="https://acme.freshdesk.com/api/v2",
        created={"id": 90412, "status": 2, "updated_at": "2026-12-26T10:00:00Z"},
        number="90412",
        ticket_path="/tickets/90412",
        list_path="/tickets",
        statuses={2: "open", 3: "pending", 4: "resolved", 5: "closed", 6: "pending"},
        bad_accounts=("", "evil.example.com", "acme.freshdesk.com.evil.com"),
    ),
]
every_desk = pytest.mark.parametrize("desk", DESKS, ids=lambda desk: desk.provider)

SECRET = "Raised by Bola in Kora."
LINK = "https://kora.test/app/interactions/1"


def _provider(desk: Desk) -> HelpDeskProvider:
    connection = HelpDeskConnection(provider=desk.provider, account=desk.account)
    return provider_with(connection, {"api_key": "key"})


def _ticket() -> OutgoingTicket:
    return OutgoingTicket(
        reference="482157",
        subject="Card not received",
        description="Ordered <b>two</b> weeks ago.",
        created_at=timezone.now(),
        contact={"name": "Ada", "phone": "+2348030000001"},
        private_lines=[SECRET],
        conversation_url=LINK,
    )


# --- Every help desk ---------------------------------------------------------------


@pytest.mark.parametrize("name", HelpDeskConnection.Provider.values)
def test_every_choice_has_a_provider_that_keeps_its_promises(name):
    found = provider_class(name)
    connection = HelpDeskConnection(provider=name, account="x")
    provider_with(connection, {})  # abstract parts missing would fail here

    if found.can_find:
        assert found.find is not HelpDeskProvider.find

    if found.can_follow:
        assert found.changed_since is not HelpDeskProvider.changed_since
        assert found.state_of is not HelpDeskProvider.state_of


def test_every_web_help_desk_is_in_this_contract():
    web = {
        name
        for name in HelpDeskConnection.Provider.values
        if issubclass(provider_class(name), ApiHelpDeskProvider)
    }
    assert web == {desk.provider for desk in DESKS}


# --- Every web help desk -----------------------------------------------------------


@every_desk
def test_only_its_own_addresses_are_accepted(desk):
    found = provider_class(desk.provider)
    assert found.clean_account(f" https://{desk.account}/ ") == desk.account

    for address in desk.bad_accounts:
        with pytest.raises(ValidationError):
            found.clean_account(address)


@every_desk
@respx.mock
async def test_a_created_ticket_has_a_number_a_link_and_a_status(desk):
    route = respx.post(url__startswith=desk.api).mock(
        return_value=httpx.Response(201, json=desk.created)
    )
    sent = await _provider(desk).create(_ticket())
    assert sent.number == desk.number
    assert sent.url.startswith(f"https://{desk.account}/")
    assert sent.state is not None and sent.state.status == TicketStatus.OPEN

    first, *later = [call.request.content.decode() for call in route.calls]
    assert "482157" in first
    # The customer may see the ticket itself, so private lines go separately.
    assert SECRET not in first and LINK not in first
    assert any(SECRET in body and LINK in body for body in later)
    assert "<b>two</b>" not in first


@every_desk
@respx.mock
async def test_a_lost_private_note_does_not_fail_the_ticket(desk):
    respx.post(url__startswith=desk.api).mock(
        side_effect=[httpx.Response(201, json=desk.created), httpx.Response(500)]
    )
    assert (await _provider(desk).create(_ticket())).number == desk.number


@every_desk
@pytest.mark.parametrize(
    ("answer", "error"),
    [
        (httpx.Response(400, json={}), RefusedError),
        (httpx.Response(422, text="not json"), RefusedError),
        (httpx.Response(401), SignInRefusedError),
        (httpx.Response(403), SignInRefusedError),
        (httpx.Response(429, headers={"Retry-After": "90"}), UnavailableError),
        (httpx.ConnectError("down"), UnavailableError),
        # The ticket may exist after any of these, so it must not just be resent.
        (httpx.ReadTimeout("slow"), UnclearError),
        (httpx.Response(408), UnclearError),
        (httpx.Response(502), UnclearError),
        (httpx.Response(201, text="not json"), UnclearError),
        (httpx.Response(201, json={}), UnclearError),
    ],
    ids=lambda value: (
        getattr(value, "__name__", None)
        or str(getattr(value, "status_code", type(value).__name__))
    ),
)
@respx.mock
async def test_each_answer_means_the_same_for_every_help_desk(desk, answer, error):
    respx.post(url__startswith=desk.api).mock(side_effect=[answer])

    with pytest.raises(error) as caught:
        await _provider(desk).create(_ticket())

    # Shown to people: it names the help desk and no address or key.
    assert "http" not in caught.value.message and "key " not in caught.value.message[:4]

    if isinstance(caught.value, UnavailableError) and isinstance(
        answer, httpx.Response
    ):
        assert caught.value.retry_after == 90


@every_desk
@respx.mock
async def test_its_statuses_become_koras(desk):
    assert desk.provider in followed_providers()

    respx.get(url__startswith=f"{desk.api}{desk.list_path}").mock(
        return_value=httpx.Response(
            200,
            json=[
                desk.row(status, number=100 + index)
                for index, status in enumerate(desk.statuses)
            ],
        )
    )

    changes = await _provider(desk).changed_since(timezone.now() - timedelta(hours=1))
    assert [state.status for state in changes.states] == list(desk.statuses.values())
    assert all(state.label and state.changed_at for state in changes.states)
    assert changes.more_after is None


@every_desk
@respx.mock
async def test_a_problem_while_reading_is_never_a_deleted_ticket(desk):
    route = respx.get(f"{desk.api}{desk.ticket_path}")
    for answer in (httpx.Response(500), httpx.Response(200, text="not json")):
        route.mock(return_value=answer)
        with pytest.raises(UnavailableError):
            await _provider(desk).state_of(desk.number)

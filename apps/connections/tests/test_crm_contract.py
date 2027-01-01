"""What every CRM must do, whichever one it is.

To add a CRM, write its provider and add one ``Crm`` below. The same tests then
prove it treats each answer the way the shared code relies on.
"""

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
import respx
from django.test import override_settings

from apps.common.outside import (
    RefusedError,
    SignInRefusedError,
    UnavailableError,
    UnclearError,
)
from apps.connections.providers import PROVIDERS
from apps.connections.providers.base import Conversation

pytestmark = [pytest.mark.integration, pytest.mark.django_db]

LINK = "http://localhost:3000/app/interactions/abc"
BACK = "http://localhost:3000/app/settings/integrations/crm"
HS = "https://api.hubapi.com/crm/objects/2026-09"
ZO = "https://www.zohoapis.eu/crm/v8"


@dataclass(frozen=True)
class Crm:
    provider: str
    secret: dict
    token_url: str
    token: dict
    # The first page of people, one of them named Ada, with more to come.
    people_url: str
    people: dict
    cursor: str
    person_id: str
    calls_url: str
    saved: dict
    # Answers a search for this person's earlier calls with one holding LINK.
    earlier: Callable


def _hubspot_earlier(mock):
    mock.get(f"{HS}/contacts/7/associations/calls").respond(
        json={"results": [{"toObjectId": 55}]}
    )
    mock.post(f"{HS}/calls/batch/read").respond(
        json={"results": [{"id": "55", "properties": {"hs_call_body": f"x {LINK}"}}]}
    )


def _zoho_earlier(mock):
    mock.get(f"{ZO}/Contacts/7/Calls").respond(
        json={"data": [{"id": "55", "Description": f"x {LINK}"}]}
    )


CRMS = [
    Crm(
        provider="hubspot",
        secret={"access_token": "t", "refresh_token": "r", "hub_id": "99"},
        token_url="https://api.hubspot.com/oauth/v3/token",
        token={
            "access_token": "new",
            "refresh_token": "r2",
            "expires_in": 1800,
            "hub_id": 99,
        },
        people_url=f"{HS}/contacts",
        people={
            "results": [
                {
                    "id": "7",
                    "properties": {
                        "firstname": "Ada",
                        "lastname": "Obi",
                        "email": "ada@example.com",
                        "phone": "+2348012345678",
                        "hubspot_owner_id": "3",
                    },
                }
            ],
            "paging": {"next": {"after": "200"}},
        },
        cursor="200",
        person_id="7",
        calls_url=f"{HS}/calls",
        saved={"id": "55"},
        earlier=_hubspot_earlier,
    ),
    Crm(
        provider="zoho",
        secret={
            "access_token": "t",
            "refresh_token": "r",
            "api": "https://www.zohoapis.eu",
            "accounts": "https://accounts.zoho.eu",
            "org_id": "99",
        },
        token_url="https://accounts.zoho.eu/oauth/v2/token",
        token={
            "access_token": "new",
            "refresh_token": "r2",
            "expires_in": 3600,
            "api_domain": "https://www.zohoapis.eu",
        },
        people_url=f"{ZO}/Contacts",
        people={
            "data": [
                {
                    "id": "7",
                    "Full_Name": "Ada Obi",
                    "Email": "ada@example.com",
                    "Phone": "+2348012345678",
                    "Mobile": None,
                    "Owner": {"name": "Tunde Bello", "id": "3"},
                }
            ],
            "info": {"more_records": True, "next_page_token": "200"},
        },
        cursor="Contacts|200",
        person_id="Contacts:7",
        calls_url=f"{ZO}/Calls",
        saved={"data": [{"code": "SUCCESS", "details": {"id": "55"}}]},
        earlier=_zoho_earlier,
    ),
]


@pytest.fixture(params=CRMS, ids=lambda crm: crm.provider)
def crm(request):
    with override_settings(
        HUBSPOT_CLIENT_ID="id",
        HUBSPOT_CLIENT_SECRET="s",
        ZOHO_CLIENT_ID="id",
        ZOHO_CLIENT_SECRET="s",
    ):
        yield request.param


@pytest.fixture
def mock():
    with respx.mock(assert_all_called=False) as router:
        router.get("https://api.hubapi.com/crm/owners/2026-09").respond(
            json={"results": [{"id": "3", "firstName": "Tunde", "lastName": "Bello"}]}
        )
        router.get(f"{ZO}/org").respond(
            json={"org": [{"zgid": "99", "company_name": "Acme"}]}
        )
        yield router


def _call(**changes) -> Conversation:
    return Conversation(
        **{
            "is_call": True,
            "title": "Incoming call",
            "body": f"Card <late> & lost\nOpen in Kora: {LINK}",
            "link": LINK,
            "inbound": True,
            "answered": True,
            "started_at": datetime(2026, 12, 29, 9, 30, tzinfo=UTC),
            "seconds": 200,
            "from_number": "+2348012345678",
            "to_number": "+2342011111111",
            **changes,
        }
    )


def test_every_crm_is_covered():
    assert {crm.provider for crm in CRMS} == set(PROVIDERS)


def test_it_is_only_offered_once_kora_is_registered(crm):
    provider = PROVIDERS[crm.provider]
    assert provider.is_ready()

    with override_settings(HUBSPOT_CLIENT_SECRET="", ZOHO_CLIENT_SECRET=""):
        assert not provider.is_ready()


def test_people_sign_in_on_the_crms_own_page(crm):
    url = PROVIDERS[crm.provider].sign_in_url(state="abc", return_to=BACK)
    query = parse_qs(urlparse(url).query)
    assert urlparse(url).scheme == "https"
    assert (query["state"], query["redirect_uri"]) == (["abc"], [BACK])
    assert "client_secret" not in url


async def test_finishing_a_sign_in(crm, mock):
    route = mock.post(crm.token_url).respond(json=crm.token)
    signed_in = await PROVIDERS[crm.provider].finish_sign_in(
        answer={"code": "c", "accounts-server": "https://accounts.zoho.eu"},
        return_to=BACK,
    )
    assert signed_in.account_id == "99"
    assert signed_in.secret["refresh_token"] == "r2"
    sent = parse_qs(route.calls[0].request.content.decode())
    assert sent["grant_type"] == ["authorization_code"]


async def test_renewing_keeps_what_the_answer_leaves_out(crm, mock):
    token = {k: v for k, v in crm.token.items() if k not in {"refresh_token", "hub_id"}}
    mock.post(crm.token_url).respond(json=token)
    renewed = await PROVIDERS[crm.provider].renew(crm.secret)
    assert renewed.secret == {**crm.secret, "access_token": "new"}


async def test_a_sign_in_that_was_taken_away(crm, mock):
    mock.post(crm.token_url).respond(400, json={"error": "invalid_code"})
    with pytest.raises(SignInRefusedError):
        await PROVIDERS[crm.provider].renew(crm.secret)


async def test_reading_people(crm, mock):
    mock.get(crm.people_url).respond(json=crm.people)
    page = await PROVIDERS[crm.provider].people(crm.secret, since=None, cursor="")
    [ada] = page.people
    assert (ada.outside_id, ada.name) == (crm.person_id, "Ada Obi")
    assert ada.phones == ["+2348012345678"]
    assert ada.owner_name == "Tunde Bello"
    assert "99" in ada.url and ada.url.endswith("/7")
    assert page.next_cursor == crm.cursor


async def test_adding_a_call_links_it_to_the_person(crm, mock):
    route = mock.post(crm.calls_url).respond(201, json=crm.saved)
    new_id = await PROVIDERS[crm.provider].add_conversation(
        crm.secret, person_id=crm.person_id, conversation=_call()
    )
    assert new_id == "55"
    sent = route.calls[0].request.content.decode()
    assert LINK in sent
    assert '"id":"7"' in sent.replace(" ", "")


async def test_finding_a_call_that_was_already_added(crm, mock):
    crm.earlier(mock)
    provider = PROVIDERS[crm.provider]
    look = {"person_id": crm.person_id}
    assert (
        await provider.find_conversation(crm.secret, conversation=_call(), **look)
        == "55"
    )
    other = _call(link="http://localhost:3000/app/interactions/other")
    assert not await provider.find_conversation(crm.secret, conversation=other, **look)


@pytest.mark.parametrize(
    ("answer", "error"),
    [
        (httpx.Response(401, json={}), SignInRefusedError),
        (httpx.Response(429, headers={"Retry-After": "9"}), UnavailableError),
        (httpx.Response(400, json={}), RefusedError),
        # It may have been saved, so it must be looked for before trying again.
        (httpx.Response(502), UnclearError),
        (httpx.ReadTimeout("slow"), UnclearError),
        (httpx.ConnectError("down"), UnavailableError),
    ],
)
async def test_what_each_answer_means(crm, mock, answer, error):
    route = mock.post(crm.calls_url)

    if isinstance(answer, Exception):
        route.side_effect = answer
    else:
        route.return_value = answer

    with pytest.raises(error):
        await PROVIDERS[crm.provider].add_conversation(
            crm.secret, person_id=crm.person_id, conversation=_call()
        )


# --- Only HubSpot ----------------------------------------------------------------


async def test_hubspot_shows_text_as_text_and_whatsapp_as_whatsapp(mock):
    route = mock.post(f"{HS}/communications").respond(201, json={"id": "9"})
    await PROVIDERS["hubspot"].add_conversation(
        CRMS[0].secret, person_id="7", conversation=_call(is_call=False)
    )
    values = json.loads(route.calls[0].request.content)["properties"]
    assert values["hs_communication_channel_type"] == "WHATS_APP"
    assert "&lt;late&gt; &amp; lost<br>" in values["hs_communication_body"]


async def test_hubspot_reads_everyone_when_too_much_changed(mock):
    mock.post(f"{HS}/contacts/search").respond(json={"total": 10_000, "results": []})
    page = await PROVIDERS["hubspot"].people(
        CRMS[0].secret, since=datetime(2026, 1, 1, tzinfo=UTC), cursor=""
    )
    assert page.read_everyone


# --- Only Zoho -------------------------------------------------------------------


async def test_zoho_never_sends_the_secret_to_another_address(mock):
    with pytest.raises(SignInRefusedError):
        await PROVIDERS["zoho"].finish_sign_in(
            answer={"code": "c", "accounts-server": "https://accounts.zoho.eu.evil.io"},
            return_to=BACK,
        )

    assert not mock.calls


async def test_zoho_reads_leads_after_contacts(mock):
    mock.get(f"{ZO}/Contacts").respond(json={"data": [], "info": {}})
    zoho = PROVIDERS["zoho"]
    page = await zoho.people(CRMS[1].secret, since=None, cursor="")
    assert page.next_cursor == "Leads"
    # Some businesses have no leads, or hide them from this person.
    mock.get(f"{ZO}/Leads").respond(403, json={"code": "NO_PERMISSION"})
    page = await zoho.people(CRMS[1].secret, since=None, cursor="Leads")
    assert (page.people, page.next_cursor) == ([], "")


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({}, {"Call_Type": "Inbound", "Call_Duration": "00:04"}),
        ({"seconds": 0}, {"Call_Duration": "00:01"}),
        ({"answered": False}, {"Call_Type": "Missed"}),
        ({"inbound": False}, {"Outbound_Call_Status": "Completed"}),
    ],
)
async def test_zoho_calls(mock, changes, expected):
    route = mock.post(f"{ZO}/Calls").respond(201, json=CRMS[1].saved)
    await PROVIDERS["zoho"].add_conversation(
        CRMS[1].secret, person_id="Contacts:7", conversation=_call(**changes)
    )
    [values] = json.loads(route.calls[0].request.content)["data"]
    assert expected.items() <= values.items()


async def test_zoho_keeps_messages_and_unanswered_calls_as_notes(mock):
    route = mock.post(f"{ZO}/Leads/7/Notes").respond(201, json=CRMS[1].saved)

    for changes in ({"is_call": False}, {"inbound": False, "answered": False}):
        await PROVIDERS["zoho"].add_conversation(
            CRMS[1].secret, person_id="Leads:7", conversation=_call(**changes)
        )

    assert route.call_count == 2

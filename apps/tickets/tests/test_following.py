"""Ticket statuses coming back from the help desk, and what a caller is told."""

from datetime import timedelta
from unittest.mock import patch

import httpx
import pytest
import respx
from django.utils import timezone

from apps.identity.models import OrganisationMembership
from apps.integrations.models import SupportCase
from apps.notifications.models import NotificationInboxItem
from apps.tickets.models import HelpDeskConnection
from apps.tickets.services import following
from apps.tickets.services.connecting import HelpDeskDetails, disconnect, save_help_desk
from testkit import factories

pytestmark = [pytest.mark.integration, pytest.mark.django_db]

ACCOUNT = "acme.freshdesk.com"
DESK = f"https://{ACCOUNT}/api/v2"
LIST = f"{DESK}/tickets"


async def _desk(organisation, **changes):
    values = {"provider": "freshdesk", "account": ACCOUNT, "status": "connected"}
    return await HelpDeskConnection.objects.acreate(
        organisation=organisation, **{**values, **changes}
    )


async def _sent(organisation, number="90412", **changes):
    values = {
        "reference": f"48{number}",
        "subject": "Card not received",
        "delivery_status": "sent",
        "provider": "freshdesk",
        "provider_account": ACCOUNT,
        "external_reference": number,
        "external_status": "Open",
        "status_checked_at": timezone.now(),
    }
    return await SupportCase.objects.acreate(
        organisation=organisation, **{**values, **changes}
    )


def _row(number="90412", status=2, at="2026-12-26T10:00:00Z", **more):
    return {"id": int(number), "status": status, "updated_at": at, **more}


def _lists(*rows):
    return respx.get(LIST).mock(return_value=httpx.Response(200, json=list(rows)))


@respx.mock
async def test_a_change_in_the_help_desk_reaches_the_ticket(organisation):
    desk = await _desk(organisation)
    ticket = await _sent(organisation)
    untouched = await _sent(organisation, "7")
    _lists(_row(status=4), _row("555", status=5))  # 555 isn't Kora's

    assert await following.follow_help_desk(desk.pk) == "followed"
    await ticket.arefresh_from_db()
    await untouched.arefresh_from_db()
    await desk.arefresh_from_db()
    assert (ticket.status, ticket.external_status) == ("resolved", "Resolved")
    assert untouched.status == "open"
    assert timezone.now() - desk.followed_to < timedelta(minutes=1)


@respx.mock
async def test_the_businesses_own_status_keeps_its_name(organisation):
    desk = await _desk(organisation)
    ticket = await _sent(organisation)
    _lists(_row(status=12))

    respx.get(f"{DESK}/ticket_fields").mock(
        return_value=httpx.Response(
            200, json=[{"choices": {"12": ["With the fraud team", "Being processed"]}}]
        )
    )

    await following.follow_help_desk(desk.pk)
    await ticket.arefresh_from_db()
    assert (ticket.status, ticket.external_status) == ("open", "With the fraud team")

    told = await following.describe_ticket(ticket, live=False)
    assert "fraud" not in str(told)


@respx.mock
async def test_an_older_answer_never_replaces_a_newer_one(organisation):
    desk = await _desk(organisation)
    ticket = await _sent(
        organisation, status="closed", external_updated_at=timezone.now()
    )
    _lists(_row(status=2, at="2026-01-01T10:00:00Z"))
    await following.follow_help_desk(desk.pk)
    await ticket.arefresh_from_db()
    assert ticket.status == "closed"


@respx.mock
async def test_a_long_list_carries_on_where_it_stopped(organisation):
    start = timezone.now() - timedelta(days=2)
    desk = await _desk(organisation, followed_to=start)
    await _sent(organisation)
    reached = start + timedelta(hours=3)
    page = [_row(str(1000 + n), at=reached.isoformat()) for n in range(100)]
    route = _lists(*page)
    await following.follow_help_desk(desk.pk)
    await desk.arefresh_from_db()
    assert route.call_count == 10
    assert desk.followed_to == reached

    # A thousand changes at one moment must not hold everything up for ever.
    await following.follow_help_desk(desk.pk)
    await desk.arefresh_from_db()
    assert timezone.now() - desk.followed_to < timedelta(minutes=1)


@respx.mock
async def test_a_deleted_ticket_is_noticed_by_the_daily_look(organisation):
    desk = await _desk(organisation)
    old = timezone.now() - timedelta(days=2)
    gone = await _sent(organisation, status_checked_at=old)
    trashed = await _sent(organisation, "8", status_checked_at=old)
    _lists()
    respx.get(f"{LIST}/90412").mock(return_value=httpx.Response(404))
    respx.get(f"{LIST}/8").mock(
        return_value=httpx.Response(200, json=_row("8", deleted=True))
    )
    respx.get(f"{DESK}/agents/me").mock(return_value=httpx.Response(200, json={}))
    await following.follow_help_desk(desk.pk)

    for ticket in (gone, trashed):
        await ticket.arefresh_from_db()
        assert (ticket.status, ticket.external_status) == ("closed", "Deleted")


@respx.mock
async def test_a_wrong_address_does_not_look_like_deleted_tickets(organisation):
    desk = await _desk(organisation)
    ticket = await _sent(organisation, status_checked_at=None)
    _lists()
    respx.get(f"{LIST}/90412").mock(return_value=httpx.Response(404))
    respx.get(f"{DESK}/agents/me").mock(return_value=httpx.Response(404))
    assert await following.follow_help_desk(desk.pk) == "try_later"
    await ticket.arefresh_from_db()
    assert ticket.status == "open"


@respx.mock
async def test_a_failed_read_starts_from_the_same_place_next_time(organisation):
    start = timezone.now() - timedelta(hours=2)
    desk = await _desk(organisation, followed_to=start)
    await _sent(organisation)
    respx.get(LIST).mock(return_value=httpx.Response(503))
    assert await following.follow_help_desk(desk.pk) == "try_later"
    await desk.arefresh_from_db()
    assert desk.followed_to == start and desk.status == "connected"


@respx.mock
async def test_a_broken_key_is_reported_once_but_a_limited_key_still_sends(
    organisation,
):
    user = await factories.UserFactory.create()
    await factories.MembershipFactory.create(
        organisation=organisation, user=user, role=OrganisationMembership.Role.OWNER
    )
    desk = await _desk(organisation)
    await _sent(organisation)
    respx.get(LIST).mock(return_value=httpx.Response(403))
    me = respx.get(f"{DESK}/agents/me").mock(return_value=httpx.Response(200, json={}))
    assert await following.follow_help_desk(desk.pk) == "partly_followed"
    await desk.arefresh_from_db()
    assert desk.status == "connected"

    me.mock(return_value=httpx.Response(401))

    with patch("apps.notifications.services.managers.deliver_notification"):
        assert await following.follow_help_desk(desk.pk) == "broken"
        assert await following.follow_help_desk(desk.pk) == "not_connected"

    await desk.arefresh_from_db()
    assert desk.status == "error"
    assert await NotificationInboxItem.objects.filter(user=user).acount() == 1


@respx.mock
async def test_only_working_connections_with_tickets_are_followed(organisation):
    desk = await _desk(organisation)
    assert await following.followed_help_desks() == []
    # The same number in another account is another ticket.
    other = await _sent(organisation, provider_account="old.freshdesk.com")
    assert await following.followed_help_desks() == []
    await _sent(organisation, "7")
    assert await following.followed_help_desks() == [str(desk.pk)]
    _lists(_row(status=5))
    await following.follow_help_desk(desk.pk)
    await other.arefresh_from_db()
    assert other.status == "open"


@respx.mock
async def test_moving_to_another_account_starts_again(organisation):
    respx.get(url__regex=r".*/agents/me").mock(
        return_value=httpx.Response(200, json={})
    )
    user = await factories.UserFactory.create()

    async def save(account):
        details = HelpDeskDetails("freshdesk", account=account, api_key="k")
        return await save_help_desk(
            organisation_id=organisation.pk, user_id=user.pk, details=details
        )

    desk = await save("acme")
    await HelpDeskConnection.objects.filter(pk=desk.pk).aupdate(
        followed_to=timezone.now()
    )
    assert (await save("acme")).followed_to is not None
    assert (await save("other")).followed_to is None
    await disconnect(organisation.pk)


# --- When a customer asks ------------------------------------------------------------


@respx.mock
async def test_a_customer_hears_the_status_right_now(organisation):
    await _desk(organisation)
    old = timezone.now() - timedelta(minutes=4)
    ticket = await _sent(organisation, status_checked_at=old)
    respx.get(f"{LIST}/90412").mock(
        return_value=httpx.Response(200, json=_row(status=4))
    )
    told = await following.describe_ticket(ticket, live=True)
    assert told["status"] == "resolved"
    assert "sorted" in told["message"]


@respx.mock
async def test_a_slow_help_desk_gives_the_last_known_status(organisation):
    await _desk(organisation)
    ticket = await _sent(organisation, status="pending", status_checked_at=None)
    respx.get(f"{LIST}/90412").mock(side_effect=httpx.ReadTimeout("slow"))
    told = await following.describe_ticket(ticket, live=True)
    assert told["status"] == "pending"


async def test_an_emailed_ticket_has_no_status_to_give(organisation):
    ticket = await _sent(
        organisation, "", provider="email", external_status="", status_checked_at=None
    )
    told = await following.describe_ticket(ticket, live=True)
    assert told["status"] == "unknown"
    assert "can't see" in told["message"]


async def test_a_reference_can_be_read_out_in_groups(organisation):
    from apps.integrations.services import get_support_case

    customer = await factories.CustomerFactory.create(organisation=organisation)
    await _sent(organisation, reference="482157", customer=customer)
    found = await get_support_case(
        organisation=organisation, customer=customer, reference="482 157"
    )
    assert found is not None

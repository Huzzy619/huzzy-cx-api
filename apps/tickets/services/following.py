"""Keep each ticket's status the same as in the business's help desk.

Every few minutes Kora asks the help desk what changed since it last asked.
That list can miss a ticket (a deleted one is simply left out), so unfinished
tickets are also looked up one by one, about once a day. When a customer asks
about a ticket, it is looked up there and then.

Any help desk with ``can_follow`` works here; nothing below is about one of them.
"""

import asyncio
import logging
from datetime import timedelta

from django.utils import timezone

from apps.common.exceptions import KoraError
from apps.integrations.models import SupportCase
from apps.tickets.models import HelpDeskConnection
from apps.tickets.providers import followed_providers, provider_for
from apps.tickets.providers.base import (
    DeliveryError,
    HelpDeskProvider,
    SignInRefusedError,
    TicketState,
)
from apps.tickets.repositories import help_desk_repository, ticket_repository
from apps.tickets.services.outage import mark_broken

logger = logging.getLogger(__name__)

DELETED = "Deleted"
# Read again from a little earlier, so clocks that disagree lose nothing.
_OVERLAP = timedelta(minutes=5)
_LOOK_AGAIN = timedelta(hours=24)
_LOOKUPS_PER_RUN = 20
# A caller is waiting on the line.
_LIVE_SECONDS = 3.0
_FRESH = timedelta(seconds=30)


async def followed_help_desks() -> list[str]:
    return [
        str(pk) for pk in await help_desk_repository.followed_ids(followed_providers())
    ]


async def follow_help_desk(connection_id) -> str:
    """Bring one business's tickets up to date."""

    connection = await HelpDeskConnection.objects.filter(
        pk=connection_id, status=HelpDeskConnection.Status.CONNECTED
    ).afirst()
    if connection is None:
        return "not_connected"

    try:
        provider = await provider_for(connection)
    except KoraError:
        await mark_broken(connection, "The saved sign-in details can't be read.")
        return "broken"

    if not provider.can_follow:
        return "not_followed"

    try:
        listed = await _read_changes(connection, provider)
        await _look_up_unfinished(connection, provider)
    except SignInRefusedError as exc:
        return await _sign_in_refused(connection, provider, exc.message)
    except DeliveryError as exc:
        # Nothing is lost: the next run starts from the same place.
        logger.warning("help desk not read id=%s: %s", connection.pk, exc.message)
        return "try_later"

    return "followed" if listed else "partly_followed"


async def _read_changes(connection, provider: HelpDeskProvider) -> bool:
    """False when this sign-in may not list tickets; single lookups still work."""

    since = connection.followed_to
    if since is None:
        since = await ticket_repository.first_sent_at(connection)
        if since is None:
            return True

    started = timezone.now()

    try:
        changes = await provider.changed_since(since - _OVERLAP)
    except SignInRefusedError:
        await provider.check()
        return False

    await _record(connection, changes.states)
    # A long list is finished over several runs. If the times don't move on,
    # skip ahead: the daily lookups cover anything missed.
    more_after = changes.more_after
    moved_on = more_after is not None and more_after > since
    # Only move from where this run began, in case another run got further.
    await HelpDeskConnection.objects.filter(
        pk=connection.pk,
        account=connection.account,
        followed_to=connection.followed_to,
    ).aupdate(followed_to=more_after if moved_on else started)

    return True


async def _look_up_unfinished(connection, provider: HelpDeskProvider) -> None:
    before = timezone.now() - _LOOK_AGAIN
    rows = await ticket_repository.unfinished(
        connection, checked_before=before, limit=_LOOKUPS_PER_RUN
    )
    for ticket in rows:
        await _look_up(ticket, provider)


async def _look_up(ticket: SupportCase, provider: HelpDeskProvider) -> None:
    state = await provider.state_of(ticket.external_reference)
    if state is not None:
        await _apply(ticket, state)
        return

    await SupportCase.objects.filter(pk=ticket.pk).aupdate(
        status=SupportCase.Status.CLOSED,
        external_status=DELETED,
        external_updated_at=None,
        status_checked_at=timezone.now(),
        updated_at=timezone.now(),
    )


async def _record(connection, states: list[TicketState]) -> None:
    """The help desk lists every ticket it has; keep only the ones Kora sent."""

    by_number = {state.number: state for state in states}
    for ticket in await ticket_repository.sent_to(connection, list(by_number)):
        await _apply(ticket, by_number[ticket.external_reference])


async def _apply(ticket: SupportCase, state: TicketState) -> None:
    known = ticket.external_updated_at
    if known and state.changed_at and state.changed_at < known:
        return

    now = timezone.now()
    changes: dict = {
        "external_updated_at": state.changed_at,
        "status_checked_at": now,
    }
    label = state.label[:100]
    if (ticket.status, ticket.external_status) != (state.status, label):
        changes |= {"status": state.status, "external_status": label, "updated_at": now}

    await SupportCase.objects.filter(pk=ticket.pk).aupdate(**changes)


async def _sign_in_refused(connection, provider, error: str) -> str:
    """Stop only when the key itself is broken: reading may just not be allowed."""

    try:
        await provider.check()
    except SignInRefusedError:
        await mark_broken(connection, error)
        return "broken"
    except DeliveryError:
        return "try_later"

    logger.warning("help desk may not be read id=%s", connection.pk)
    return "not_allowed"


# --- When a customer asks --------------------------------------------------------

_NOT_KNOWN = (
    "This ticket is with the team, but you can't see how far they have got. Say "
    "so honestly, don't give a status, and offer a colleague."
)
_WHAT_TO_SAY: dict[str, str] = {
    SupportCase.Status.OPEN: (
        "The team has the ticket and it isn't finished. Don't promise a time."
    ),
    SupportCase.Status.PENDING: (
        "The team is waiting on something before they can finish. You don't know "
        "what, so don't guess. Offer a colleague if they want details."
    ),
    SupportCase.Status.RESOLVED: (
        "The team marked it resolved. Ask if it is sorted for them. If not, offer "
        "a colleague."
    ),
    SupportCase.Status.CLOSED: (
        "The ticket is closed. Don't say the problem was solved: ask if it is "
        "sorted for them. If not, offer a colleague."
    ),
}


async def describe_ticket(ticket: SupportCase, *, live: bool) -> dict:
    """What an AI agent may tell a verified customer about their ticket.

    The help desk's own word for the status stays out: it is written for staff.
    """

    if live:
        await _refresh(ticket)

    found = {
        "found": True,
        "reference": ticket.reference,
        "subject": ticket.subject,
        "status": ticket.status,
    }

    if ticket.external_status:
        return {**found, "message": _WHAT_TO_SAY[ticket.status]}
    if ticket.delivery_status == SupportCase.Delivery.KEPT:
        return found

    return {**found, "status": "unknown", "message": _NOT_KNOWN}


async def _refresh(ticket: SupportCase) -> None:
    """Ask the help desk now. If it is slow, the last known status will do."""

    if (
        ticket.provider not in followed_providers()
        or not ticket.external_reference
        or ticket.delivery_status != SupportCase.Delivery.SENT
    ):
        return

    checked = ticket.status_checked_at
    if checked and timezone.now() - checked < _FRESH:
        return

    connection = await help_desk_repository.for_ticket(ticket)
    if connection is None:
        return

    try:
        async with asyncio.timeout(_LIVE_SECONDS):
            await _look_up(ticket, await provider_for(connection))
    except (DeliveryError, KoraError, TimeoutError) as exc:
        logger.warning(
            "ticket status not refreshed ticket=%s: %s", ticket.pk, type(exc).__name__
        )
        return

    await ticket.arefresh_from_db(fields=["status", "external_status"])

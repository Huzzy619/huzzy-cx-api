"""Tickets as the console shows and works with them."""

from apps.common.exceptions import NotFoundError
from apps.integrations.models import SupportCase
from apps.tickets.repositories import ticket_repository
from apps.tickets.services import delivery
from apps.tickets.services.raising import NewTicket, raise_ticket, start_sending


async def get_ticket(*, organisation_id, ticket_id) -> SupportCase:
    row = await ticket_repository.in_organisation(
        organisation_id=organisation_id, ticket_id=ticket_id
    )
    if row is None:
        raise NotFoundError("Ticket not found.")

    return row


async def raise_from_console(new: NewTicket) -> SupportCase:
    raised = await raise_ticket(new)
    return await get_ticket(
        organisation_id=new.organisation_id, ticket_id=raised.ticket.pk
    )


async def send_again(*, organisation_id, ticket_id) -> SupportCase:
    ticket = await delivery.queue_again(
        organisation_id=organisation_id, ticket_id=ticket_id
    )
    await start_sending(ticket)
    return await get_ticket(organisation_id=organisation_id, ticket_id=ticket_id)


async def mark_arrived(*, organisation_id, ticket_id, number: str) -> SupportCase:
    await delivery.mark_arrived(
        organisation_id=organisation_id, ticket_id=ticket_id, number=number
    )
    return await get_ticket(organisation_id=organisation_id, ticket_id=ticket_id)

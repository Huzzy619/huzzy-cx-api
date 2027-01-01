"""Raise tickets and follow them to the help desk."""

from uuid import UUID

from ninja import Router
from ninja.pagination import paginate

from apps.common.exceptions import KoraError
from apps.common.http import kora_http
from apps.common.pagination import PageEnvelope
from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer, require_permission
from apps.tickets.repositories import ticket_repository
from apps.tickets.schemas import (
    ArrivedIn,
    DeliveryName,
    TicketDraftOut,
    TicketIn,
    TicketOut,
)
from apps.tickets.services import drafting, tickets
from apps.tickets.services.raising import NewTicket

router = Router(tags=["tickets"], auth=UniversalAuthBearer())


@router.get("", response=list[TicketOut])
@paginate(PageEnvelope)
@require_permission(Permission.INTERACTIONS_READ)
async def list_tickets(
    request,
    q: str = "",
    delivery: DeliveryName | None = None,
    interaction_id: UUID | None = None,
    customer_id: UUID | None = None,
):
    """Tickets raised by people and AI agents.

    Can be narrowed by delivery state, conversation or customer.

    Used by: web Tickets (/app/tickets), conversation page and customer page.
    """

    return ticket_repository.search(
        organisation_id=request.auth.organisation_id,
        query=q,
        delivery=delivery or "",
        interaction_id=interaction_id,
        customer_id=customer_id,
    )


@router.get("/draft", response=TicketDraftOut)
@require_permission(Permission.INTERACTIONS_ACTION)
async def draft(
    request, interaction_id: UUID | None = None, customer_id: UUID | None = None
):
    """A suggested description and contact for a new ticket, from the conversation so
    far.

    Used by: web ticket form, when it opens.
    """

    try:
        return await drafting.draft_ticket(
            organisation_id=request.auth.organisation_id,
            interaction_id=interaction_id,
            customer_id=customer_id,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc


@router.post("", response={201: TicketOut})
@require_permission(Permission.INTERACTIONS_ACTION)
async def raise_ticket(request, payload: TicketIn):
    """Raise a ticket and send it to the help desk.

    Used by: web ticket form on the conversation page, customer page, Omnichannel
    and Intervene.
    """

    try:
        return 201, await tickets.raise_from_console(
            NewTicket(
                organisation_id=request.auth.organisation_id,
                raised_by_id=request.auth.user_id,
                **payload.model_dump(),
            )
        )
    except KoraError as exc:
        raise kora_http(exc) from exc


@router.post("/{ticket_id}/send", response=TicketOut)
@require_permission(Permission.INTERACTIONS_ACTION)
async def send_again(request, ticket_id: UUID):
    """Send a ticket to the help desk again after it failed.

    Used by: web Tickets, and the ticket list on conversations, customers and the
    desk.
    """

    try:
        return await tickets.send_again(
            organisation_id=request.auth.organisation_id, ticket_id=ticket_id
        )
    except KoraError as exc:
        raise kora_http(exc) from exc


@router.post("/{ticket_id}/arrived", response=TicketOut)
@require_permission(Permission.INTERACTIONS_ACTION)
async def mark_arrived(request, ticket_id: UUID, payload: ArrivedIn):
    """Say a ticket did reach the help desk, with its number there, when Kora couldn't
    tell.

    Used by: web Tickets.
    """

    try:
        return await tickets.mark_arrived(
            organisation_id=request.auth.organisation_id,
            ticket_id=ticket_id,
            number=payload.number,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc

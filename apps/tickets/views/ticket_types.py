"""The kinds of ticket a business raises."""

from uuid import UUID

from ninja import Router

from apps.common.exceptions import KoraError
from apps.common.http import kora_http
from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer, require_permission
from apps.tickets.schemas import TicketTypeIn, TicketTypeOut
from apps.tickets.services import types

router = Router(tags=["ticket-types"], auth=UniversalAuthBearer())


@router.get("", response=list[TicketTypeOut])
@require_permission(Permission.INTERACTIONS_ACTION)
async def list_types(request):
    """The kinds of ticket people and agents can raise.

    Used by: web Settings > Integrations > Help desk, and the ticket form on
    conversations, customers and the desk.
    """

    return await types.ticket_types(request.auth.organisation_id)


@router.post("", response={201: TicketTypeOut})
@require_permission(Permission.WORKFLOWS_PUBLISH)
async def add_type(request, payload: TicketTypeIn):
    """Add a kind of ticket.

    Used by: web Settings > Integrations > Help desk.
    """

    try:
        return 201, await types.save_type(
            organisation_id=request.auth.organisation_id, data=payload.model_dump()
        )
    except KoraError as exc:
        raise kora_http(exc) from exc


@router.put("/{type_id}", response=TicketTypeOut)
@require_permission(Permission.WORKFLOWS_PUBLISH)
async def change_type(request, type_id: UUID, payload: TicketTypeIn):
    """Change a kind of ticket.

    Used by: web Settings > Integrations > Help desk.
    """

    try:
        return await types.save_type(
            organisation_id=request.auth.organisation_id,
            type_id=type_id,
            data=payload.model_dump(),
        )
    except KoraError as exc:
        raise kora_http(exc) from exc


@router.delete("/{type_id}", response={204: None})
@require_permission(Permission.WORKFLOWS_PUBLISH)
async def delete_type(request, type_id: UUID):
    """Remove a kind of ticket.

    Used by: web Settings > Integrations > Help desk.
    """

    try:
        await types.delete_type(
            organisation_id=request.auth.organisation_id, type_id=type_id
        )
    except KoraError as exc:
        raise kora_http(exc) from exc

    return 204, None

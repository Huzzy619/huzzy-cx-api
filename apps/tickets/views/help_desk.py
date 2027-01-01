"""Connect the help desk a business already uses."""

from ninja import Router

from apps.common.exceptions import KoraError
from apps.common.http import kora_http
from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer, require_permission
from apps.tickets.schemas import (
    CodeIn,
    HelpDeskIn,
    HelpDeskOptionsOut,
    HelpDeskOut,
    HelpDeskState,
    SentTestOut,
    TicketToolOut,
)
from apps.tickets.services import connecting
from apps.tickets.utils import tool_out

router = Router(tags=["help-desk"], auth=UniversalAuthBearer())


@router.get("", response=HelpDeskState)
@require_permission(Permission.INTERACTIONS_ACTION)
async def get_help_desk(request):
    """The connected help desk, or null when there isn't one.

    Used by: web Settings > Integrations > Help desk and Tickets.
    """

    return {"help_desk": await connecting.get_help_desk(request.auth.organisation_id)}


@router.put("", response=HelpDeskOut)
@require_permission(Permission.WORKFLOWS_PUBLISH)
async def save_help_desk(request, payload: HelpDeskIn):
    """Connect a help desk, or change its details.

    Used by: web Settings > Integrations > Help desk.
    """

    try:
        return await connecting.save_help_desk(
            organisation_id=request.auth.organisation_id,
            user_id=request.auth.user_id,
            details=connecting.HelpDeskDetails(**payload.model_dump()),
        )
    except KoraError as exc:
        raise kora_http(exc) from exc


@router.delete("", response={204: None})
@require_permission(Permission.WORKFLOWS_PUBLISH)
async def disconnect(request):
    """Disconnect the help desk. Tickets stay in Kora.

    Used by: web Settings > Integrations > Help desk.
    """

    try:
        await connecting.disconnect(request.auth.organisation_id)
    except KoraError as exc:
        raise kora_http(exc) from exc
    return 204, None


@router.get("/options", response=HelpDeskOptionsOut)
@require_permission(Permission.WORKFLOWS_PUBLISH)
async def options(request):
    """The choices the help desk offers, such as its groups, for the setup form.

    Used by: web Settings > Integrations > Help desk.
    """

    try:
        return await connecting.options(request.auth.organisation_id)
    except KoraError as exc:
        raise kora_http(exc) from exc


@router.get("/tools", response=list[TicketToolOut])
@require_permission(Permission.WORKFLOWS_PUBLISH)
async def ticket_tools(request):
    """The organisation's own tools that could create tickets, for a help desk without
    a built-in connection.

    Used by: web Settings > Integrations > Help desk.
    """

    rows = await connecting.ticket_tools(request.auth.organisation_id)
    return [tool_out(row) for row in rows]


@router.post("/test", response=SentTestOut)
@require_permission(Permission.WORKFLOWS_PUBLISH)
async def send_test_ticket(request):
    """Send a test ticket.

    Some help desks then need the code from that ticket, to prove it arrived.

    Used by: web Settings > Integrations > Help desk.
    """

    try:
        result = await connecting.send_test_ticket(
            organisation_id=request.auth.organisation_id,
            user_id=request.auth.user_id,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc

    return {
        "help_desk": result.connection,
        "number": result.number,
        "url": result.url,
        "needs_code": result.needs_code,
    }


@router.post("/confirm", response=HelpDeskOut)
@require_permission(Permission.WORKFLOWS_PUBLISH)
async def confirm_code(request, payload: CodeIn):
    """Finish connecting by entering the code from the test ticket. Tries are limited.

    Used by: web Settings > Integrations > Help desk.
    """

    try:
        return await connecting.confirm_code(
            organisation_id=request.auth.organisation_id, code=payload.code
        )
    except KoraError as exc:
        raise kora_http(exc) from exc

"""Connect the CRM a business already uses."""

from uuid import UUID

from ninja import Router

from apps.common.exceptions import KoraError
from apps.common.http import kora_http
from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer, require_permission
from apps.connections.schemas import (
    CrmName,
    CrmState,
    RecordOut,
    SignInAnswer,
    SignInOut,
    SwitchesIn,
    TryAgainIn,
)
from apps.connections.services import conversations, overview, sign_in

router = Router(tags=["crm"], auth=UniversalAuthBearer())


@router.get("", response=CrmState)
@require_permission(Permission.INTERACTIONS_READ)
async def get_crm(request):
    """The connected CRM, its switches and how syncing is going.

    Used by: web Settings > Integrations > CRM.
    """

    return await overview.crm_state(request.auth.organisation_id)


@router.post("/sign-in/{provider}", response=SignInOut)
@require_permission(Permission.WORKFLOWS_PUBLISH)
async def start_sign_in(request, provider: CrmName):
    """The CRM's own sign-in address, to send the browser to.

    Used by: web Settings > Integrations > CRM, Connect.
    """

    try:
        url = sign_in.start_sign_in(
            organisation_id=request.auth.organisation_id,
            user_id=request.auth.user_id,
            provider=provider,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc

    return {"url": url}


@router.post("/sign-in", response=CrmState)
@require_permission(Permission.WORKFLOWS_PUBLISH)
async def finish_sign_in(request, payload: SignInAnswer):
    """Finish connecting with what the CRM sent back, and start the first sync.

    Used by: web Settings > Integrations > CRM, on return from the CRM.
    """

    answer = payload.model_dump(exclude={"accounts_server"})
    answer["accounts-server"] = payload.accounts_server

    try:
        connection = await sign_in.finish_sign_in(
            organisation_id=request.auth.organisation_id,
            user_id=request.auth.user_id,
            answer=answer,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc

    from workers.connection_tasks import read_people

    read_people.delay(str(connection.pk))

    return await overview.crm_state(request.auth.organisation_id)


@router.patch("", response=CrmState)
@require_permission(Permission.WORKFLOWS_PUBLISH)
async def change_switches(request, payload: SwitchesIn):
    """Turn parts of the CRM sync on or off.

    Used by: web Settings > Integrations > CRM.
    """

    try:
        await sign_in.change_switches(
            organisation_id=request.auth.organisation_id,
            user_id=request.auth.user_id,
            changes=payload.model_dump(exclude_unset=True),
        )
    except KoraError as exc:
        raise kora_http(exc) from exc

    return await overview.crm_state(request.auth.organisation_id)


@router.delete("", response={204: None})
@require_permission(Permission.WORKFLOWS_PUBLISH)
async def disconnect(request):
    """Disconnect the CRM and stop syncing.

    Used by: web Settings > Integrations > CRM.
    """

    try:
        await sign_in.disconnect(
            organisation_id=request.auth.organisation_id, user_id=request.auth.user_id
        )
    except KoraError as exc:
        raise kora_http(exc) from exc

    return 204, None


@router.get("/conversations", response=list[RecordOut])
@require_permission(Permission.WORKFLOWS_PUBLISH)
async def list_conversations(request, needs_you: bool = False):
    """Conversations sent to the CRM, or only those that need someone to act.

    Used by: web Settings > Integrations > CRM.
    """

    return await overview.recent_records(
        request.auth.organisation_id, needs_you=needs_you
    )


@router.post("/conversations/{record_id}/try-again", response={204: None})
@require_permission(Permission.WORKFLOWS_PUBLISH)
async def try_again(request, record_id: UUID, payload: TryAgainIn):
    """Send a conversation to the CRM again, with the right person chosen when the
    match was unclear.

    Used by: web Settings > Integrations > CRM.
    """

    try:
        record = await conversations.try_again(
            organisation_id=request.auth.organisation_id,
            record_id=record_id,
            person_id=payload.person_id,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc

    from workers.connection_tasks import add_conversation

    add_conversation.delay(str(record.pk))

    return 204, None

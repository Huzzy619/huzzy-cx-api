"""High-risk action definitions: the approval policy behind high-risk tools."""

from uuid import UUID

from ninja import Router

from apps.actions.schemas import DefinitionCreate, DefinitionOut, DefinitionUpdate
from apps.actions.services import definitions
from apps.common.exceptions import KoraError
from apps.common.http import kora_http
from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer, require_permission

router = Router(tags=["action-definitions"], auth=UniversalAuthBearer())


@router.get("", response=list[DefinitionOut])
@require_permission(Permission.WORKFLOWS_PUBLISH)
async def list_definitions(request):
    return await definitions.list_definitions(
        organisation_id=request.auth.organisation_id
    )


@router.get("/{definition_id}", response=DefinitionOut)
@require_permission(Permission.WORKFLOWS_PUBLISH)
async def get_definition(request, definition_id: UUID):
    try:
        return await definitions.get_definition(
            organisation_id=request.auth.organisation_id, definition_id=definition_id
        )
    except KoraError as exc:
        raise kora_http(exc) from exc


@router.post("", response={201: DefinitionOut})
@require_permission(Permission.ORGANISATIONS_MANAGE)
async def create_definition(request, payload: DefinitionCreate):
    try:
        row = await definitions.create_definition(
            organisation_id=request.auth.organisation_id,
            data=payload.model_dump(mode="json"),
        )
    except KoraError as exc:
        raise kora_http(exc) from exc
    return 201, row


@router.patch("/{definition_id}", response=DefinitionOut)
@require_permission(Permission.ORGANISATIONS_MANAGE)
async def update_definition(request, definition_id: UUID, payload: DefinitionUpdate):
    try:
        return await definitions.update_definition(
            organisation_id=request.auth.organisation_id,
            definition_id=definition_id,
            data=payload.model_dump(mode="json", exclude_unset=True),
        )
    except KoraError as exc:
        raise kora_http(exc) from exc

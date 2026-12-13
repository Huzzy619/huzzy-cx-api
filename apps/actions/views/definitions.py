"""High-risk action definitions: the approval policy behind high-risk tools."""

from decimal import Decimal
from uuid import UUID

from ninja import Router, Schema
from pydantic import Field

from apps.actions.services import definitions
from apps.common.exceptions import KoraError
from apps.common.http import kora_http
from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer, require_permission

router = Router(tags=["action-definitions"], auth=UniversalAuthBearer())


class TierIn(Schema):
    max_amount: Decimal | None = None  # None: every amount above the others
    roles: list[str] = Field(min_length=1)


class DefinitionCreate(Schema):
    code: str = Field(min_length=1, max_length=80, pattern=r"^[a-z0-9][a-z0-9_.-]*$")
    maximum_amount: Decimal = Field(gt=0)
    tiers: list[TierIn] = Field(min_length=1)
    currency: str = Field(default="NGN", min_length=3, max_length=3)
    requires_verified_customer: bool = True
    allow_ai_initiation: bool = False
    approval_sla_hours: int = Field(default=24, ge=1, le=720)
    compensate_api_ref: str = Field(default="", max_length=255)
    input_schema: dict = Field(default_factory=dict)
    is_active: bool = True


class DefinitionUpdate(Schema):
    maximum_amount: Decimal | None = Field(default=None, gt=0)
    tiers: list[TierIn] | None = None
    currency: str | None = Field(default=None, min_length=3, max_length=3)
    requires_verified_customer: bool | None = None
    allow_ai_initiation: bool | None = None
    approval_sla_hours: int | None = Field(default=None, ge=1, le=720)
    compensate_api_ref: str | None = Field(default=None, max_length=255)
    input_schema: dict | None = None
    is_active: bool | None = None


class DefinitionOut(Schema):
    id: UUID
    code: str
    currency: str
    tiers: list[dict]
    maximum_amount: Decimal
    requires_verified_customer: bool
    allow_ai_initiation: bool
    approval_sla_hours: int
    compensate_api_ref: str
    input_schema: dict
    policy_version: int
    is_active: bool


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

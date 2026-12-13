"""Support cases the voice agent can look up for verified callers."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from ninja import Router, Schema
from ninja.pagination import paginate
from pydantic import Field

from apps.common.exceptions import KoraError
from apps.common.http import kora_http
from apps.common.pagination import PageEnvelope
from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer, require_permission
from apps.integrations.services import support_cases

router = Router(tags=["support-cases"], auth=UniversalAuthBearer())

Status = Literal["open", "pending", "resolved", "closed"]


class CaseCreate(Schema):
    subject: str = Field(min_length=1, max_length=255)
    customer_id: UUID | None = None
    reference: str = Field(default="", max_length=64)
    external_reference: str = Field(default="", max_length=255)


class CaseUpdate(Schema):
    subject: str | None = Field(default=None, min_length=1, max_length=255)
    status: Status | None = None
    external_reference: str | None = Field(default=None, max_length=255)


class CaseOut(Schema):
    id: UUID
    reference: str
    subject: str
    status: str
    customer_id: UUID | None
    external_reference: str
    created_via: str
    created_at: datetime
    updated_at: datetime


@router.get("", response=list[CaseOut])
@paginate(PageEnvelope)
@require_permission(Permission.INTERACTIONS_READ)
async def list_cases(
    request, status: Status | None = None, customer_id: UUID | None = None
):
    return support_cases.cases_for(
        organisation_id=request.auth.organisation_id,
        status=status or "",
        customer_id=customer_id,
    )


@router.get("/{case_id}", response=CaseOut)
@require_permission(Permission.INTERACTIONS_READ)
async def get_case(request, case_id: UUID):
    try:
        return await support_cases.get_case(
            organisation_id=request.auth.organisation_id, case_id=case_id
        )
    except KoraError as exc:
        raise kora_http(exc) from exc


@router.post("", response={201: CaseOut})
@require_permission(Permission.INTERACTIONS_ACTION)
async def open_case(request, payload: CaseCreate):
    try:
        row = await support_cases.open_case(
            organisation_id=request.auth.organisation_id,
            subject=payload.subject,
            customer_id=payload.customer_id,
            reference=payload.reference,
            external_reference=payload.external_reference,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc
    return 201, row


@router.patch("/{case_id}", response=CaseOut)
@require_permission(Permission.INTERACTIONS_ACTION)
async def update_case(request, case_id: UUID, payload: CaseUpdate):
    try:
        return await support_cases.update_case(
            organisation_id=request.auth.organisation_id,
            case_id=case_id,
            data=payload.model_dump(exclude_unset=True),
        )
    except KoraError as exc:
        raise kora_http(exc) from exc

"""Support cases the voice agent can look up for verified callers."""

from uuid import UUID

from ninja import Router
from ninja.pagination import paginate

from apps.common.exceptions import KoraError
from apps.common.http import kora_http
from apps.common.pagination import PageEnvelope
from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer, require_permission
from apps.integrations.schemas import (
    CaseCreate,
    CaseOut,
    CaseUpdate,
    SupportCaseStatus,
)
from apps.integrations.services import support_cases

router = Router(tags=["support-cases"], auth=UniversalAuthBearer())


@router.get("", response=list[CaseOut])
@paginate(PageEnvelope)
@require_permission(Permission.INTERACTIONS_READ)
async def list_cases(
    request, status: SupportCaseStatus | None = None, customer_id: UUID | None = None
):
    """Support cases, by status or customer.

    Used by: the public API, with an API key. No app screen; the console shows the
    same records under Tickets.
    """

    return support_cases.cases_for(
        organisation_id=request.auth.organisation_id,
        status=status or "",
        customer_id=customer_id,
    )


@router.get("/{case_id}", response=CaseOut)
@require_permission(Permission.INTERACTIONS_READ)
async def get_case(request, case_id: UUID):
    """One support case.

    Used by: the public API, with an API key. No app screen; the console shows the
    same records under Tickets.
    """

    try:
        return await support_cases.get_case(
            organisation_id=request.auth.organisation_id, case_id=case_id
        )
    except KoraError as exc:
        raise kora_http(exc) from exc


@router.post("", response={201: CaseOut})
@require_permission(Permission.INTERACTIONS_ACTION)
async def open_case(request, payload: CaseCreate):
    """Open a support case for a customer.

    Used by: no app screen; the console raises tickets instead.
    """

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
    """Change a support case. Only the fields sent are changed.

    Used by: no app screen; the console shows the same records under Tickets.
    """

    try:
        return await support_cases.update_case(
            organisation_id=request.auth.organisation_id,
            case_id=case_id,
            data=payload.model_dump(exclude_unset=True),
        )
    except KoraError as exc:
        raise kora_http(exc) from exc

"""Customer routes."""

from uuid import UUID

from django.http import HttpResponse
from ninja import Router
from ninja.errors import HttpError
from ninja.pagination import paginate

from apps.common.client import client_for
from apps.common.exceptions import KoraError
from apps.common.pagination import PageEnvelope
from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer, require_permission
from apps.customers.schemas import (
    CustomerCreate,
    CustomerDetailRead,
    CustomerRead,
    IdentifierRevealOut,
)
from apps.customers.services.customers import (
    CreateCustomerService,
    ListCustomersService,
    customer_detail,
    reveal_identifier,
)

router = Router(tags=["customers"], auth=UniversalAuthBearer())


def _http(exc: KoraError) -> HttpError:
    return HttpError(exc.http_status, exc.message)


@router.get("", response=list[CustomerRead])
@paginate(PageEnvelope)
@require_permission(Permission.INTERACTIONS_READ)
async def list_customers(request, q: str | None = None):
    return await ListCustomersService(
        organisation_id=request.auth.organisation_id, q=q
    ).process()


@router.post("", response={201: CustomerRead})
@require_permission(Permission.ORGANISATIONS_MANAGE)
async def post_customer(request, payload: CustomerCreate):
    try:
        customer = await CreateCustomerService(
            organisation_id=request.auth.organisation_id,
            display_name=payload.display_name,
            external_reference=payload.external_reference,
            phone=payload.phone,
        ).process()
    except KoraError as exc:
        raise _http(exc) from exc
    return 201, customer


@router.get("/{customer_id}", response=CustomerDetailRead)
@require_permission(Permission.INTERACTIONS_READ)
async def get_customer(request, customer_id: UUID):
    return await customer_detail(
        organisation_id=request.auth.organisation_id, customer_id=customer_id
    )


@router.post(
    "/{customer_id}/identifiers/{identifier_id}/reveal",
    response=IdentifierRevealOut,
)
@require_permission(Permission.INTERACTIONS_RECORD)
async def reveal_customer_identifier(
    request, response: HttpResponse, customer_id: UUID, identifier_id: UUID
):
    """Audited reveal of one masked identifier. Same gate as transcripts and
    recordings; the response must never be cached."""

    client = client_for(request)
    result = await reveal_identifier(
        principal=request.auth,
        customer_id=customer_id,
        identifier_id=identifier_id,
        client=f"{client.kind}/{client.platform}" if client.is_mobile else "web",
    )
    response["Cache-Control"] = "no-store"
    return result

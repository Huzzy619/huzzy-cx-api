"""Customer routes."""

from uuid import UUID

from django.http import HttpResponse
from ninja import File, Form, Router
from ninja.files import UploadedFile
from ninja.pagination import paginate

from apps.common.client import client_for
from apps.common.exceptions import KoraError, ValidationError
from apps.common.http import kora_http
from apps.common.pagination import PageEnvelope
from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer, require_permission
from apps.customers.schemas import (
    CustomerCreate,
    CustomerDetailRead,
    CustomerListItem,
    CustomerRead,
    CustomerUpdate,
    IdentifierRevealOut,
    IdentityCheckIn,
    IdentityCheckOut,
    ImportGuide,
    ImportResult,
)
from apps.customers.services import file_import, identity_check
from apps.customers.services.customers import (
    CreateCustomerService,
    ListCustomersService,
    customer_detail,
    reveal_identifier,
    update_customer,
)

router = Router(tags=["customers"], auth=UniversalAuthBearer())


@router.get("", response=list[CustomerListItem])
@paginate(PageEnvelope)
@require_permission(Permission.INTERACTIONS_READ)
async def list_customers(request, q: str | None = None):
    """Customers in the organisation. ``q`` searches them.

    Used by: web Customers (/app/customers) and the command palette; mobile
    Customers; also the public API, with an API key.
    """

    return await ListCustomersService(
        organisation_id=request.auth.organisation_id, q=q
    ).process()


@router.post("", response={201: CustomerRead})
@require_permission(Permission.ORGANISATIONS_MANAGE)
async def post_customer(request, payload: CustomerCreate):
    """Create one customer.

    Used by: no app calls it yet; the console adds customers by import.
    """

    try:
        customer = await CreateCustomerService(
            organisation_id=request.auth.organisation_id,
            display_name=payload.display_name,
            external_reference=payload.external_reference,
            email=payload.email,
            phone=payload.phone,
        ).process()
    except KoraError as exc:
        raise kora_http(exc) from exc

    return 201, customer


# Fixed paths come before /{customer_id}.
@router.get("/identity-check", response=IdentityCheckOut)
@require_permission(Permission.INTERACTIONS_READ)
async def get_identity_check(request):
    """How callers prove who they are, and whether someone has chosen that yet.

    Used by: web Settings > Identity check.
    """

    organisation_id = request.auth.organisation_id
    return {
        "method": await identity_check.identity_method(organisation_id),
        "chosen": await identity_check.has_chosen(organisation_id),
    }


@router.put("/identity-check", response=IdentityCheckOut)
@require_permission(Permission.ORGANISATIONS_MANAGE)
async def put_identity_check(request, payload: IdentityCheckIn):
    """Choose how callers prove who they are.

    Used by: web Settings > Identity check.
    """

    method = await identity_check.choose_identity_method(
        organisation_id=request.auth.organisation_id,
        user_id=request.auth.user_id,
        method=payload.method,
    )
    return {"method": method, "chosen": True}


@router.get("/import", response=ImportGuide)
@require_permission(Permission.WORKFLOWS_PUBLISH)
async def get_import_guide(request):
    """The columns a customer file can have, and a template to start from.

    Used by: web Customers > Import.
    """

    return {
        "columns": list(file_import.COLUMNS),
        "template": file_import.template_csv(),
    }


@router.post("/import", response=ImportResult)
@require_permission(Permission.WORKFLOWS_PUBLISH)
async def post_import(
    request,
    file: File[UploadedFile],
    columns: Form[str] = "{}",
    check_only: Form[bool] = True,
):
    """Import customers from a CSV file, up to 5 MB.

    Used by: web Customers > Import.
    """

    try:
        if (file.size or 0) > file_import.MAX_BYTES:
            raise ValidationError("The file is larger than 5 MB.")
        return await file_import.import_customers(
            organisation_id=request.auth.organisation_id,
            user_id=request.auth.user_id,
            content=file.read(),
            columns=file_import.chosen_columns(columns),
            check_only=check_only,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc


@router.patch("/{customer_id}", response=CustomerRead)
@require_permission(Permission.WORKFLOWS_PUBLISH)
async def patch_customer(request, customer_id: UUID, payload: CustomerUpdate):
    """Change a customer's details. Only the fields sent are changed.

    Used by: web customer page (/app/customers/[id]), Edit.
    """

    try:
        return await update_customer(
            organisation_id=request.auth.organisation_id,
            customer_id=customer_id,
            user_id=request.auth.user_id,
            changes=payload.model_dump(exclude_unset=True),
        )
    except KoraError as exc:
        raise kora_http(exc) from exc


@router.get("/{customer_id}", response=CustomerDetailRead)
@require_permission(Permission.INTERACTIONS_READ)
async def get_customer(request, customer_id: UUID):
    """One customer.

    The full email is only shown to people who can publish workflows; others get it
    masked.

    Used by: web customer page, and the customer panel on conversations, approvals
    and the desk; mobile customer page; also the public API, with an API key.
    """

    return await customer_detail(
        organisation_id=request.auth.organisation_id,
        customer_id=customer_id,
        full_email=request.auth.has_permission(Permission.WORKFLOWS_PUBLISH),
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
    recordings; the response must never be cached.

    Used by: mobile customer page.
    """

    client = client_for(request)
    result = await reveal_identifier(
        principal=request.auth,
        customer_id=customer_id,
        identifier_id=identifier_id,
        client=f"{client.kind}/{client.platform}" if client.is_mobile else "web",
    )

    response["Cache-Control"] = "no-store"

    return result

"""Organisation credit wallet + Lago billing endpoints."""

from ninja import Query, Router
from ninja.pagination import paginate

from apps.billing.schemas import (
    BillingPaymentStatusRead,
    BillingStatusRead,
    BillingSummaryRead,
    CreditLedgerEntryRead,
    CreditsRead,
    CreditsTopUpInput,
    InvoicesRead,
)
from apps.billing.services.operations import (
    GetBillingStatusService,
    GetBillingSummaryService,
    GetCreditsService,
    GetPaymentStatusService,
    ListCreditLedgerService,
    ListInvoicesService,
    TopUpCreditsService,
)
from apps.common.exceptions import KoraError
from apps.common.http import kora_http
from apps.common.pagination import PageEnvelope
from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer, require_permission

router = Router(tags=["billing"], auth=UniversalAuthBearer())


@router.get("/credits", response=CreditsRead)
@require_permission(Permission.BILLING_READ)
async def get_credits(request):
    """The credit balance.

    Used by: web Settings > Billing > Credits and Settings.
    """

    return await GetCreditsService(
        organisation_id=request.auth.organisation_id
    ).process()


@router.get("/credits/ledger", response=list[CreditLedgerEntryRead])
@paginate(PageEnvelope)
@require_permission(Permission.BILLING_READ)
async def list_credit_ledger(
    request,
    reason: str | None = Query(None),  # type: ignore[misc]
    direction: str | None = Query(None),  # type: ignore[misc]
):
    """Paginated credit ledger: top-ups, holds, settlements, and releases.

    Used by: web Settings > Billing > Usage log.
    """

    return await ListCreditLedgerService(
        organisation_id=request.auth.organisation_id,
        reason=reason,
        direction=direction,
    ).process()


@router.get("/summary", response=BillingSummaryRead)
@require_permission(Permission.BILLING_READ)
async def get_billing_summary(request):
    """Balance and this month's conversations by channel (M11, phone Billing).

    Used by: mobile Billing.
    """

    return await GetBillingSummaryService(
        organisation_id=request.auth.organisation_id
    ).process()


@router.get("/invoices", response=InvoicesRead)
@require_permission(Permission.BILLING_READ)
async def get_invoices(request):
    """The latest invoices, newest first, with their PDF links.

    Used by: mobile Billing.
    """

    return await ListInvoicesService(
        organisation_id=request.auth.organisation_id
    ).process()


@router.get("/status", response=BillingStatusRead)
@require_permission(Permission.BILLING_READ)
async def get_billing_status(request):
    """Whether billing is set up and working, so the screen can explain itself when it
    isn't.

    Used by: web Settings > Billing.
    """

    return await GetBillingStatusService(
        organisation_id=request.auth.organisation_id
    ).process()


@router.get("/payments/{reference}", response=BillingPaymentStatusRead)
@require_permission(Permission.BILLING_READ)
async def get_payment_status(request, reference: str):
    """What happened to one payment.

    Used by: web Settings > Billing, on return from the payment page.
    """

    return await GetPaymentStatusService(
        organisation_id=request.auth.organisation_id,
        reference=reference,
    ).process()


@router.post("/credits/top-up", response=CreditsRead)
@require_permission(Permission.BILLING_TOP_UP)
async def post_top_up(request, payload: CreditsTopUpInput):
    """Buy credits.

    Returns the payment page to open. The idempotency key stops a double click
    charging twice.

    Used by: web Settings > Billing > Credits, Top up credits.
    """

    try:
        return await TopUpCreditsService(
            organisation_id=request.auth.organisation_id,
            user_id=request.auth.user_id,
            amount=payload.amount,
            idempotency_key=payload.idempotency_key,
        ).process()
    except KoraError as exc:
        raise kora_http(exc) from exc

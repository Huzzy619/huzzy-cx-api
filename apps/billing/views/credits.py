"""Organisation credit wallet + Lago billing endpoints."""

from ninja import Query, Router
from ninja.errors import HttpError
from ninja.pagination import paginate

from apps.billing.cache import billing_read_cache
from apps.billing.models import BillingPaymentIntent, CreditLedgerEntry
from apps.billing.schemas import (
    BillingPaymentStatusRead,
    BillingStatusRead,
    BillingSummaryRead,
    CreditLedgerEntryRead,
    CreditsRead,
    CreditsTopUpInput,
    InvoicesRead,
)
from apps.billing.services.credits import credits_snapshot, ledger_entries_queryset
from apps.billing.services.invoices import billing_summary, list_invoices
from apps.billing.services.topup import billing_status, request_top_up
from apps.common.exceptions import KoraError
from apps.common.pagination import PageEnvelope
from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer, require_permission
from apps.organisations.models import Organisation

router = Router(tags=["billing"], auth=UniversalAuthBearer())


def _http(exc: KoraError) -> HttpError:
    return HttpError(exc.http_status, exc.message)


async def _enrich(snap: dict, org: Organisation) -> CreditsRead:
    status = await billing_status(organisation=org)
    snap.setdefault("pending_lago_top_up", False)
    snap.setdefault("checkout_url", None)
    snap.setdefault("payment_reference", None)
    snap["lago_configured"] = status["lago_configured"]
    snap["lago_linked"] = status["lago_linked"]
    # Keep top-up checkout messaging when present; otherwise default linked copy.
    if (
        status["lago_linked"]
        and not snap.get("checkout_url")
        and not snap.get("pending_lago_top_up")
        and not snap.get("payment_reference")
    ):
        snap["message"] = (
            "Cloud graded simulations use credits topped up via Lago. "
            "Interactive Kora tests stay free."
        )
    elif status["lago_linked"] and "message" not in snap:
        snap["message"] = (
            "Cloud graded simulations use credits topped up via Lago. "
            "Interactive Kora tests stay free."
        )
    return CreditsRead(**snap)


@router.get("/credits", response=CreditsRead)
@require_permission(Permission.BILLING_READ)
async def get_credits(request):
    org_id = request.auth.organisation_id

    async def build() -> dict:
        org = await Organisation.objects.aget(id=org_id)
        snap = await credits_snapshot(organisation=org)
        return (await _enrich(snap, org)).model_dump(mode="json")

    return await billing_read_cache.aget_or_build(build, "credits", scope_id=org_id)


@router.get("/credits/ledger", response=list[CreditLedgerEntryRead])
@paginate(PageEnvelope)
@require_permission(Permission.BILLING_READ)
async def list_credit_ledger(
    request,
    reason: str | None = Query(None),  # type: ignore[misc]
    direction: str | None = Query(None),  # type: ignore[misc]
):
    """Paginated credit ledger: top-ups, holds, settlements, and releases."""

    if direction and direction not in {"credit", "debit", "neutral"}:
        raise HttpError(400, "direction must be credit, debit, or neutral.")
    if reason:
        allowed = {choice.value for choice in CreditLedgerEntry.Reason}
        if reason not in allowed:
            raise HttpError(400, "Unknown ledger reason.")
    org = await Organisation.objects.aget(id=request.auth.organisation_id)
    return ledger_entries_queryset(
        organisation=org,
        reason=reason,
        direction=direction,
    )


@router.get("/summary", response=BillingSummaryRead)
@require_permission(Permission.BILLING_READ)
async def get_billing_summary(request):
    """Balance and this month's conversations by channel (M11, phone Billing)."""

    org_id = request.auth.organisation_id

    async def build() -> dict:
        org = await Organisation.objects.aget(id=org_id)
        return await billing_summary(organisation=org)

    return await billing_read_cache.aget_or_build(build, "summary", scope_id=org_id)


@router.get("/invoices", response=InvoicesRead)
@require_permission(Permission.BILLING_READ)
async def get_invoices(request):
    """The latest invoices from Lago, newest first, with their PDF links."""

    org_id = request.auth.organisation_id

    async def build() -> dict:
        org = await Organisation.objects.aget(id=org_id)
        return await list_invoices(organisation=org)

    return await billing_read_cache.aget_or_build(
        build, "invoices", scope_id=org_id, ttl=120
    )


@router.get("/status", response=BillingStatusRead)
@require_permission(Permission.BILLING_READ)
async def get_billing_status(request):
    org_id = request.auth.organisation_id

    async def build() -> dict:
        org = await Organisation.objects.aget(id=org_id)
        return await billing_status(organisation=org)

    status = await billing_read_cache.aget_or_build(build, "status", scope_id=org_id)
    return BillingStatusRead(**status)


@router.get("/payments/{reference}", response=BillingPaymentStatusRead)
@require_permission(Permission.BILLING_READ)
async def get_payment_status(request, reference: str):
    intent = await BillingPaymentIntent.objects.filter(
        organisation_id=request.auth.organisation_id,
        reference=reference,
    ).afirst()
    if intent is None:
        raise HttpError(404, "Payment not found.")
    top_up = (intent.provider_payload or {}).get("kora_wallet_top_up") or {}
    return BillingPaymentStatusRead(
        reference=intent.reference,
        status=intent.status,
        amount_cents=intent.amount_cents,
        currency=intent.currency,
        purpose=intent.purpose,
        top_up_credits=top_up.get("credits"),
    )


@router.post("/credits/top-up", response=CreditsRead)
@require_permission(Permission.BILLING_TOP_UP)
async def post_top_up(request, payload: CreditsTopUpInput):
    org = await Organisation.objects.aget(id=request.auth.organisation_id)
    # Paystack needs a deliverable receipt address; older workspaces may have
    # no billing_email, so fall back to the signed-in owner.
    email = (getattr(org, "billing_email", "") or "").strip()
    if not email and request.auth.user_id:
        from apps.identity.models import User

        email = (
            await User.objects.filter(id=request.auth.user_id)
            .values_list("email", flat=True)
            .afirst()
        ) or ""
    try:
        snap = await request_top_up(
            organisation=org,
            amount=payload.amount,
            idempotency_key=payload.idempotency_key,
            email=email,
        )
    except KoraError as exc:
        raise _http(exc) from exc
    return await _enrich(snap, org)

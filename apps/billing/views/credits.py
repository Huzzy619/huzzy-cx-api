"""Organisation credit wallet + Lago billing endpoints."""

from __future__ import annotations

from ninja import Router
from ninja.errors import HttpError

from apps.billing.schemas import (
    BillingStatusRead,
    CreditsRead,
    CreditsTopUpInput,
    ProvisionBillingInput,
)
from apps.billing.services.credits import credits_snapshot
from apps.billing.services.provision import provision_organisation_billing
from apps.billing.services.topup import billing_status, request_top_up
from apps.common.exceptions import KoraError
from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer
from apps.organisations.models import Organisation

router = Router(tags=["billing"], auth=UniversalAuthBearer())


def _http(exc: KoraError) -> HttpError:
    return HttpError(exc.http_status, exc.message)


async def _enrich(snap: dict, org: Organisation) -> CreditsRead:
    status = await billing_status(organisation=org)
    snap.setdefault("pending_lago_top_up", False)
    snap.setdefault("checkout_url", None)
    snap.setdefault("payment_reference", None)
    snap["lago_linked"] = status["lago_linked"]
    snap["dev_grant_allowed"] = status["dev_grant_allowed"]
    # Keep top-up checkout messaging when present; otherwise default linked copy.
    if (
        status["lago_linked"]
        and not snap.get("checkout_url")
        and not snap.get("pending_lago_top_up")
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
async def get_credits(request):
    request.auth.require(Permission.BILLING_READ)
    org = await Organisation.objects.aget(id=request.auth.organisation_id)
    snap = await credits_snapshot(organisation=org)
    return await _enrich(snap, org)


@router.get("/status", response=BillingStatusRead)
async def get_billing_status(request):
    request.auth.require(Permission.BILLING_READ)
    org = await Organisation.objects.aget(id=request.auth.organisation_id)
    status = await billing_status(organisation=org)
    return BillingStatusRead(**status)


@router.post("/provision", response=BillingStatusRead)
async def post_provision(request, payload: ProvisionBillingInput):
    request.auth.require(Permission.BILLING_TOP_UP)
    org = await Organisation.objects.aget(id=request.auth.organisation_id)
    try:
        await provision_organisation_billing(
            organisation=org,
            currency=payload.currency,
            email=payload.email,
        )
    except KoraError as exc:
        raise _http(exc) from exc
    status = await billing_status(organisation=org)
    return BillingStatusRead(**status)


@router.post("/credits/top-up", response=CreditsRead)
async def post_top_up(request, payload: CreditsTopUpInput):
    request.auth.require(Permission.BILLING_TOP_UP)
    org = await Organisation.objects.aget(id=request.auth.organisation_id)
    try:
        snap = await request_top_up(
            organisation=org,
            amount=payload.amount,
            idempotency_key=payload.idempotency_key,
        )
    except KoraError as exc:
        raise _http(exc) from exc
    return await _enrich(snap, org)

"""HTTP operations for the organisation's plan, credit wallet and payments.

Reads go through ``billing_read_cache``. Domain failures raise ``KoraError``;
the views map them to HTTP errors.
"""

import logging
from typing import Any
from urllib.parse import urlencode

from django.conf import settings
from ninja.errors import HttpError

from apps.billing.cache import billing_read_cache
from apps.billing.lago_client import LagoAPIError, LagoUnavailableError
from apps.billing.models import CreditLedgerEntry
from apps.billing.payment_gateways.paystack.client import (
    PaystackError,
    PaystackNotConfiguredError,
)
from apps.billing.repositories import billing_payment_intent_repository
from apps.billing.schemas import (
    BillingPaymentStatusRead,
    BillingStatusRead,
    CreditsRead,
)
from apps.billing.services.invoices import billing_summary, list_invoices
from apps.billing.services.paystack.webhooks import handle_paystack_webhook
from apps.billing.services.plans.subscriptions import (
    cancel_subscription,
    change_plan,
    keep_subscription,
    subscription_snapshot,
)
from apps.billing.services.wallet.credits import (
    credits_snapshot,
    ledger_entries_queryset,
)
from apps.billing.services.wallet.topup import billing_status, request_top_up
from apps.common.base_service import BaseService
from apps.identity.repositories import user_repository
from apps.organisations.models import Organisation
from apps.organisations.repositories import organisation_repository

logger = logging.getLogger(__name__)


async def _organisation(organisation_id) -> Organisation:
    return await organisation_repository.aget(pk=organisation_id)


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
            "Graded test runs in the cloud use prepaid credits. "
            "Interactive tests stay free."
        )
    elif status["lago_linked"] and "message" not in snap:
        snap["message"] = (
            "Graded test runs in the cloud use prepaid credits. "
            "Interactive tests stay free."
        )

    return CreditsRead(**snap)


# --- Subscription ---------------------------------------------------------------


class GetSubscriptionService(BaseService):
    def __init__(self, *, organisation_id):
        self.organisation_id = organisation_id

    async def process(self, *args: Any, **kwargs: Any):
        async def build() -> dict:
            return await subscription_snapshot(
                organisation=await _organisation(self.organisation_id)
            )

        return await billing_read_cache.aget_or_build(
            build, "subscription", scope_id=self.organisation_id
        )


class ChangePlanService(BaseService):
    def __init__(self, *, organisation_id, plan_code: str, idempotency_key):
        self.organisation_id = organisation_id
        self.plan_code = plan_code
        self.idempotency_key = idempotency_key

    async def process(self, *args: Any, **kwargs: Any):
        return await change_plan(
            organisation=await _organisation(self.organisation_id),
            plan_code=self.plan_code,
            idempotency_key=self.idempotency_key,
        )


class CancelSubscriptionService(BaseService):
    def __init__(self, *, organisation_id):
        self.organisation_id = organisation_id

    async def process(self, *args: Any, **kwargs: Any):
        return await cancel_subscription(
            organisation=await _organisation(self.organisation_id),
        )


class KeepSubscriptionService(BaseService):
    def __init__(self, *, organisation_id):
        self.organisation_id = organisation_id

    async def process(self, *args: Any, **kwargs: Any):
        return await keep_subscription(
            organisation=await _organisation(self.organisation_id),
        )


# --- Credits, summary, invoices, status -----------------------------------------


class GetCreditsService(BaseService):
    def __init__(self, *, organisation_id):
        self.organisation_id = organisation_id

    async def process(self, *args: Any, **kwargs: Any):
        org_id = self.organisation_id

        async def build() -> dict:
            org = await _organisation(org_id)
            snap = await credits_snapshot(organisation=org)
            return (await _enrich(snap, org)).model_dump(mode="json")

        return await billing_read_cache.aget_or_build(build, "credits", scope_id=org_id)


class ListCreditLedgerService(BaseService):
    def __init__(self, *, organisation_id, reason: str | None, direction: str | None):
        self.organisation_id = organisation_id
        self.reason = reason
        self.direction = direction

    async def process(self, *args: Any, **kwargs: Any):
        """A lazy QuerySet, so the view can paginate it."""

        direction, reason = self.direction, self.reason
        if direction and direction not in {"credit", "debit", "neutral"}:
            raise HttpError(400, "direction must be credit, debit, or neutral.")

        if reason:
            allowed = {choice.value for choice in CreditLedgerEntry.Reason}
            if reason not in allowed:
                raise HttpError(400, "Unknown ledger reason.")

        org = await _organisation(self.organisation_id)
        return ledger_entries_queryset(
            organisation=org,
            reason=reason,
            direction=direction,
        )


class GetBillingSummaryService(BaseService):
    def __init__(self, *, organisation_id):
        self.organisation_id = organisation_id

    async def process(self, *args: Any, **kwargs: Any):
        org_id = self.organisation_id

        async def build() -> dict:
            return await billing_summary(organisation=await _organisation(org_id))

        return await billing_read_cache.aget_or_build(build, "summary", scope_id=org_id)


class ListInvoicesService(BaseService):
    def __init__(self, *, organisation_id):
        self.organisation_id = organisation_id

    async def process(self, *args: Any, **kwargs: Any):
        org_id = self.organisation_id

        async def build() -> dict:
            return await list_invoices(organisation=await _organisation(org_id))

        return await billing_read_cache.aget_or_build(
            build, "invoices", scope_id=org_id, ttl=120
        )


class GetBillingStatusService(BaseService):
    def __init__(self, *, organisation_id):
        self.organisation_id = organisation_id

    async def process(self, *args: Any, **kwargs: Any) -> BillingStatusRead:
        org_id = self.organisation_id

        async def build() -> dict:
            return await billing_status(organisation=await _organisation(org_id))

        status = await billing_read_cache.aget_or_build(
            build, "status", scope_id=org_id
        )

        return BillingStatusRead(**status)


# --- Payments -------------------------------------------------------------------


class GetPaymentStatusService(BaseService):
    def __init__(self, *, organisation_id, reference: str):
        self.organisation_id = organisation_id
        self.reference = reference

    async def process(self, *args: Any, **kwargs: Any) -> BillingPaymentStatusRead:
        intent = await billing_payment_intent_repository.in_organisation(
            organisation_id=self.organisation_id,
            reference=self.reference,
        )
        if intent is None:
            raise HttpError(404, "Payment not found.")

        return BillingPaymentStatusRead(
            reference=intent.reference,
            status=intent.status,
            amount_cents=intent.amount_cents,
            currency=intent.currency,
            purpose=intent.purpose,
            top_up_credits=intent.top_up.get("credits"),
        )


class TopUpCreditsService(BaseService):
    def __init__(self, *, organisation_id, user_id, amount: int, idempotency_key):
        self.organisation_id = organisation_id
        self.user_id = user_id
        self.amount = amount
        self.idempotency_key = idempotency_key

    async def process(self, *args: Any, **kwargs: Any) -> CreditsRead:
        org = await _organisation(self.organisation_id)
        # Paystack needs a deliverable receipt address; older workspaces may have
        # no billing_email, so fall back to the signed-in owner.
        email = (getattr(org, "billing_email", "") or "").strip()
        if not email and self.user_id:
            email = (await user_repository.aemail_for_id(self.user_id)) or ""

        snap = await request_top_up(
            organisation=org,
            amount=self.amount,
            idempotency_key=self.idempotency_key,
            email=email,
        )

        return await _enrich(snap, org)


class PaymentReturnService(BaseService):
    """Reconcile a payment the customer just came back from, then say where the
    browser goes next (the billing settings page)."""

    def __init__(self, *, reference: str):
        self.reference = reference

    async def process(self, *args: Any, **kwargs: Any) -> str:
        ref = self.reference
        base = (getattr(settings, "FRONTEND_URL", "") or "").rstrip("/")
        params = {"checkout": "return"}

        if ref:
            try:
                await handle_paystack_webhook(
                    {"event": "charge.success", "data": {"reference": ref}}
                )
            except (PaystackError, PaystackNotConfiguredError) as exc:
                logger.warning(
                    "Could not verify Paystack return reference=%s error=%s",
                    ref,
                    exc,
                )
            except (LagoAPIError, LagoUnavailableError) as exc:
                logger.error(
                    "Could not reconcile Lago invoice for Paystack return reference=%s",
                    ref,
                    exc_info=exc,
                )

            params["reference"] = ref

        path = f"/app/settings/billing?{urlencode(params)}"

        if not base:
            return path

        return f"{base}{path}"

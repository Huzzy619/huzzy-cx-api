"""Billing ops query and action helpers."""

from asgiref.sync import async_to_sync
from django.db.models import Q, QuerySet

from apps.billing.models import BillingCustomerLink, BillingPaymentIntent
from apps.common.models import ProviderLog
from apps.organisations.models import Organisation
from backoffice.control_room.org_lookup import resolve_org as resolve_org


def unresolved_provider_logs(*, limit: int = 50) -> QuerySet[ProviderLog]:
    return ProviderLog.objects.filter(resolved=False).order_by("-created_at")[:limit]


def recent_payment_intents(
    *, org: Organisation | None = None, limit: int = 30
) -> QuerySet[BillingPaymentIntent]:
    qs = BillingPaymentIntent.objects.select_related("organisation").order_by(
        "-created_at"
    )

    if org is not None:
        qs = qs.filter(organisation=org)

    return qs[:limit]


def orgs_missing_billing_link(*, limit: int = 50) -> list[Organisation]:
    linked_ids = BillingCustomerLink.objects.values_list("organisation_id", flat=True)
    return list(
        Organisation.objects.exclude(id__in=linked_ids)
        .filter(status=Organisation.Status.ACTIVE)
        .order_by("slug")[:limit]
    )


def orgs_with_incomplete_lago(
    *, org: Organisation | None = None, limit: int = 50
) -> QuerySet[BillingCustomerLink]:
    qs = (
        BillingCustomerLink.objects.select_related("organisation")
        .filter(Q(lago_wallet_id="") | Q(lago_customer_id=""))
        .order_by("organisation__slug")
    )

    if org is not None:
        qs = qs.filter(organisation=org)

    return qs[:limit]


def billing_metrics(*, org: Organisation | None = None) -> dict[str, int]:
    intents = BillingPaymentIntent.objects.all()
    missing = Organisation.objects.filter(status=Organisation.Status.ACTIVE).exclude(
        id__in=BillingCustomerLink.objects.values_list("organisation_id", flat=True)
    )

    if org is not None:
        intents = intents.filter(organisation=org)
        missing = missing.filter(pk=org.pk)

    return {
        "unresolved_logs": ProviderLog.objects.filter(resolved=False).count(),
        "failed_intents": intents.filter(
            status=BillingPaymentIntent.Status.FAILED
        ).count(),
        "pending_intents": intents.filter(
            status__in=[
                BillingPaymentIntent.Status.CREATED,
                BillingPaymentIntent.Status.PENDING,
            ]
        ).count(),
        "missing_links": missing.count(),
    }


def enqueue_provider_log_retry(log: ProviderLog) -> str:
    """Re-queue async processing for an unresolved ProviderLog. Returns task id."""

    payload = log.data or {}

    if log.provider == ProviderLog.Providers.PAYSTACK:
        from workers.billing_tasks import process_paystack_webhook

        async_result = process_paystack_webhook.delay(
            payload, provider_log_id=str(log.id)
        )
    elif log.provider == ProviderLog.Providers.LAGO:
        from workers.billing_tasks import process_lago_webhook

        async_result = process_lago_webhook.delay(payload, provider_log_id=str(log.id))
    else:
        raise ValueError(f"Unsupported provider: {log.provider}")

    return str(async_result.id)


def provision_billing(organisation: Organisation) -> BillingCustomerLink:
    from apps.billing.services.lago.provision import provision_organisation_billing

    return async_to_sync(provision_organisation_billing)(organisation=organisation)


def grant_credits(
    *,
    organisation: Organisation,
    amount: int,
    reason: str = "",
    idempotency_key: str = "",
) -> int:
    """Staff-only credit grant. Returns the resulting wallet balance."""

    import uuid

    from apps.billing.models import CreditLedgerEntry
    from apps.billing.services.wallet.credits import top_up_credits

    if amount <= 0:
        raise ValueError("Amount must be a positive integer.")

    key = (idempotency_key or "").strip() or f"staff-grant:{uuid.uuid4()}"
    wallet = top_up_credits.sync(
        organisation=organisation,
        amount=amount,
        idempotency_key=key,
        reason=CreditLedgerEntry.Reason.GRANT,
        metadata={"source": "staff_ops", "note": reason},
    )

    return wallet.balance


def organisation_for_provider_log(log: ProviderLog) -> Organisation | None:
    """Best-effort org resolution from payment intent reference in the payload."""

    data = log.data or {}
    reference = ""

    if isinstance(data, dict):
        reference = str(
            data.get("reference") or (data.get("data") or {}).get("reference") or ""
        )

    if not reference:
        return None

    intent = (
        BillingPaymentIntent.objects.select_related("organisation")
        .filter(reference=reference)
        .first()
    )

    return intent.organisation if intent else None

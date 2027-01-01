"""Staff pages for billing: provider logs, retries and billing setup."""

from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from apps.common.models import ProviderLog
from apps.common.staff_ops_audit import record_staff_ops_action
from apps.organisations.models import Organisation

from . import services
from .conf import panel_config


@panel_config.permission_required("billing_overview")
def index(request):
    org_query = request.GET.get("org", "").strip()
    org = services.resolve_org(org_query) if org_query else None
    metrics = services.billing_metrics(org=org)
    missing = services.orgs_missing_billing_link()

    if org is not None:
        missing = [o for o in missing if o.pk == org.pk]

    context = panel_config.get_context(
        request,
        title="Billing Ops",
        metrics=metrics,
        org_query=org_query,
        filtered_org=org,
        unresolved_logs=list(services.unresolved_provider_logs()),
        payment_intents=list(services.recent_payment_intents(org=org)),
        missing_links=missing,
        incomplete_links=list(services.orgs_with_incomplete_lago(org=org)),
    )

    return render(request, "admin/dcr_billing_ops/index.html", context)


@panel_config.permission_required("provider_log_detail")
def provider_log_detail(request, log_id):
    log = get_object_or_404(ProviderLog, pk=log_id)
    context = panel_config.get_context(
        request,
        title=f"ProviderLog {log.provider}",
        log=log,
        related_org=services.organisation_for_provider_log(log),
    )
    return render(request, "admin/dcr_billing_ops/provider_log_detail.html", context)


@require_POST
@panel_config.permission_required("provider_log_retry")
def provider_log_retry(request, log_id):
    log = get_object_or_404(ProviderLog, pk=log_id)

    try:
        task_id = services.enqueue_provider_log_retry(log)
        record_staff_ops_action(
            request=request,
            action="billing.provider_log.retry",
            resource_type="provider_log",
            resource_id=str(log.id),
            organisation=services.organisation_for_provider_log(log),
            metadata={"provider": log.provider, "task_id": task_id},
        )

        messages.success(
            request,
            f"Queued {log.provider} webhook retry (task {task_id}).",
        )
    except Exception as exc:  # noqa: BLE001
        messages.error(request, f"Retry failed: {exc}")

    return redirect(
        reverse("dcr_billing_ops:provider_log_detail", kwargs={"log_id": log.id})
    )


@require_POST
@panel_config.permission_required("billing_provision")
def provision_org(request, org_id):
    organisation = get_object_or_404(Organisation, pk=org_id)

    try:
        link = services.provision_billing(organisation)
        record_staff_ops_action(
            request=request,
            action="billing.lago.provision",
            resource_type="billing_customer_link",
            resource_id=str(link.id),
            organisation=organisation,
            metadata={"lago_wallet_id": link.lago_wallet_id},
        )

        messages.success(
            request,
            f"Provisioned Lago for {organisation.slug} "
            f"(wallet={link.lago_wallet_id or 'pending'}).",
        )
    except Exception as exc:  # noqa: BLE001
        messages.error(request, f"Provisioning failed: {exc}")

    return redirect(f"{reverse('dcr_billing_ops:index')}?org={organisation.slug}")


@require_POST
@panel_config.permission_required("billing_provision")
def grant_credits(request):
    """Staff credit grant (demo/discount/compensation). Audited on the ledger."""

    org_query = (request.POST.get("org") or "").strip()
    organisation = services.resolve_org(org_query)
    if organisation is None:
        messages.error(request, "Unknown organisation. Use the exact slug or UUID.")
        return redirect(reverse("dcr_billing_ops:index"))

    try:
        amount = int(request.POST.get("amount") or 0)
    except TypeError, ValueError:
        messages.error(request, "Amount must be a whole number of credits.")
        return redirect(f"{reverse('dcr_billing_ops:index')}?org={org_query}")

    reason = (request.POST.get("reason") or "").strip()
    idempotency_key = (request.POST.get("idempotency_key") or "").strip()

    try:
        balance = services.grant_credits(
            organisation=organisation,
            amount=amount,
            reason=reason,
            idempotency_key=idempotency_key,
        )

        record_staff_ops_action(
            request=request,
            action="billing.credits.grant",
            resource_type="organisation",
            resource_id=str(organisation.id),
            organisation=organisation,
            metadata={
                "amount": amount,
                "reason": reason,
                "idempotency_key": idempotency_key,
                "balance": balance,
            },
        )

        messages.success(
            request,
            f"Granted {amount} credits to {organisation.slug} (balance {balance}).",
        )
    except Exception as exc:  # noqa: BLE001
        messages.error(request, f"Grant failed: {exc}")

    return redirect(f"{reverse('dcr_billing_ops:index')}?org={organisation.slug}")

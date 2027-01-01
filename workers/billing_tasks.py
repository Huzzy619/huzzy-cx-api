"""Celery tasks for billing provider webhooks (Paystack / Lago)."""

import logging
from typing import Any

from asgiref.sync import async_to_sync

from apps.common.tasks import shared_task

logger = logging.getLogger(__name__)


@shared_task(
    name="workers.billing_tasks.process_paystack_webhook",
    bind=True,
    max_retries=5,
    default_retry_delay=30,
)
def process_paystack_webhook(
    self, payload: dict[str, Any], provider_log_id: str | None = None
) -> dict[str, Any]:
    from apps.billing.services.paystack.webhooks import handle_paystack_webhook
    from apps.common.provider_logs import resolve_provider_log

    try:
        result = async_to_sync(handle_paystack_webhook)(
            payload, provider_log_id=provider_log_id
        )
        async_to_sync(resolve_provider_log)(provider_log_id, result=result)
        return result
    except Exception as exc:  # noqa: BLE001
        logger.exception(
            "Paystack webhook processing failed provider_log_id=%s",
            provider_log_id,
        )
        async_to_sync(resolve_provider_log)(provider_log_id, exception=exc)
        raise self.retry(exc=exc) from exc


@shared_task(
    name="workers.billing_tasks.provision_billing_link",
    bind=True,
    max_retries=5,
    default_retry_delay=60,
)
def provision_billing_link(self, organisation_id: str) -> dict[str, Any]:
    """Link a freshly created organisation to a Lago customer/wallet.

    Runs once at signup so the customer never provisions billing by hand. If
    Lago is briefly unreachable the task retries; ``ensure_billing_link`` at
    top-up time is the last-resort fallback.
    """

    from apps.billing.lago_client import LagoUnavailableError, lago_configured
    from apps.billing.services.lago.provision import provision_organisation_billing
    from apps.organisations.models import Organisation

    if not lago_configured():
        return {"skipped": "lago_not_configured", "organisation_id": organisation_id}

    organisation = Organisation.objects.filter(id=organisation_id).first()
    if organisation is None:
        return {"skipped": "unknown_organisation", "organisation_id": organisation_id}

    try:
        link = async_to_sync(provision_organisation_billing)(organisation=organisation)
    except LagoUnavailableError as exc:
        logger.warning(
            "Lago unreachable provisioning org=%s; retrying", organisation_id
        )
        raise self.retry(exc=exc) from exc
    except Exception as exc:  # noqa: BLE001
        # A bad plan/customer payload will not heal by retrying; top-up falls
        # back to ensure_billing_link() with a readable error.
        logger.exception("Lago provisioning failed org=%s", organisation_id)
        return {
            "ok": False,
            "organisation_id": organisation_id,
            "error": exc.__class__.__name__,
        }

    return {
        "ok": True,
        "organisation_id": organisation_id,
        "lago_wallet_id": link.lago_wallet_id,
    }


@shared_task(
    name="workers.billing_tasks.process_lago_webhook",
    bind=True,
    max_retries=5,
    default_retry_delay=30,
)
def process_lago_webhook(
    self, payload: dict[str, Any], provider_log_id: str | None = None
) -> dict[str, Any]:
    from apps.billing.services.lago.webhooks import handle_lago_webhook
    from apps.common.provider_logs import resolve_provider_log

    try:
        result = async_to_sync(handle_lago_webhook)(
            payload, provider_log_id=provider_log_id
        )
        async_to_sync(resolve_provider_log)(provider_log_id, result=result)
        return result
    except Exception as exc:  # noqa: BLE001
        logger.exception(
            "Lago webhook processing failed provider_log_id=%s",
            provider_log_id,
        )
        async_to_sync(resolve_provider_log)(provider_log_id, exception=exc)
        raise self.retry(exc=exc) from exc

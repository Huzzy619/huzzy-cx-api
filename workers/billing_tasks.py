"""Celery tasks for billing provider webhooks (Paystack / Lago)."""

from __future__ import annotations

import logging
from typing import Any

from asgiref.sync import async_to_sync
from celery import shared_task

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
    from apps.billing.services.paystack_webhooks import handle_paystack_webhook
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
    name="workers.billing_tasks.process_lago_webhook",
    bind=True,
    max_retries=5,
    default_retry_delay=30,
)
def process_lago_webhook(
    self, payload: dict[str, Any], provider_log_id: str | None = None
) -> dict[str, Any]:
    from apps.billing.services.webhooks import handle_lago_webhook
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

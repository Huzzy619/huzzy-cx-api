"""Public Paystack webhook receiver — verify, log, enqueue Celery."""

import json
import logging

from asgiref.sync import sync_to_async
from ninja import Router
from ninja.errors import HttpError

from apps.billing.payment_gateways import get_gateway
from apps.common.models import ProviderLog
from apps.common.provider_logs import create_provider_log

logger = logging.getLogger(__name__)

router = Router(tags=["paystack-webhooks"])


@router.post("", response={200: dict}, auth=None, include_in_schema=False)
async def receive_paystack_webhook(request):
    """Receive payment results from Paystack, the payment provider.

    Unsigned requests are refused.

    Used by: Paystack. Results show in Settings > Billing.
    """

    body = request.body
    signature = request.headers.get("x-paystack-signature") or ""
    gateway = get_gateway("paystack")
    if not gateway.verify_webhook_signature(body=body, signature_header=signature):
        raise HttpError(403, "Invalid Paystack webhook signature.")

    try:
        payload = json.loads(body.decode("utf-8") if isinstance(body, bytes) else body)
    except (ValueError, UnicodeDecodeError) as exc:
        raise HttpError(400, "Invalid JSON payload.") from exc

    if not isinstance(payload, dict):
        raise HttpError(400, "Webhook payload must be an object.")

    provider_log = await create_provider_log(
        provider=ProviderLog.Providers.PAYSTACK,
        data=payload,
        kind=str(payload.get("event") or ""),
    )

    from workers.billing_tasks import process_paystack_webhook

    await sync_to_async(process_paystack_webhook.delay)(payload, str(provider_log.id))

    logger.info(
        "Paystack webhook queued provider_log_id=%s event=%s",
        provider_log.id,
        payload.get("event"),
    )

    return {
        "ok": True,
        "queued": True,
        "provider_log_id": str(provider_log.id),
    }

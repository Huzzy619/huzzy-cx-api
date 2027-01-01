"""Public Lago webhook receiver — verify, log, enqueue Celery."""

import json
import logging

from asgiref.sync import sync_to_async
from ninja import Router
from ninja.errors import HttpError

from apps.billing.services.lago.webhooks import verify_lago_signature
from apps.common.models import ProviderLog
from apps.common.provider_logs import create_provider_log

logger = logging.getLogger(__name__)

router = Router(tags=["lago-webhooks"])


@router.post("", response={200: dict}, auth=None, include_in_schema=False)
async def receive_lago_webhook(request):
    """Receive invoice and subscription changes from Lago, the billing engine.

    Unsigned requests are refused.

    Used by: Lago. Results show in Settings > Billing.
    """

    body = request.body

    signature = (
        request.headers.get("X-Lago-Signature")
        or request.headers.get("X-Lago-Signature-V2")
        or request.headers.get("Lago-Signature")
        or ""
    )

    if not verify_lago_signature(body=body, signature_header=signature):
        raise HttpError(401, "Invalid Lago webhook signature.")

    try:
        payload = json.loads(body.decode("utf-8") if isinstance(body, bytes) else body)
    except (ValueError, UnicodeDecodeError) as exc:
        raise HttpError(400, "Invalid JSON payload.") from exc

    if not isinstance(payload, dict):
        raise HttpError(400, "Webhook payload must be an object.")

    kind = str(
        payload.get("webhook_type")
        or payload.get("event_type")
        or payload.get("object_type")
        or ""
    )

    provider_log = await create_provider_log(
        provider=ProviderLog.Providers.LAGO,
        data=payload,
        kind=kind,
    )

    from workers.billing_tasks import process_lago_webhook

    await sync_to_async(process_lago_webhook.delay)(payload, str(provider_log.id))

    logger.info(
        "Lago webhook queued provider_log_id=%s type=%s",
        provider_log.id,
        kind,
    )

    return {
        "ok": True,
        "queued": True,
        "provider_log_id": str(provider_log.id),
    }

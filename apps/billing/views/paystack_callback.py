"""Public Paystack checkout return URL with server-side payment reconciliation."""

import logging
from urllib.parse import urlencode

from django.conf import settings
from django.http import HttpResponseRedirect
from ninja import Router

from apps.billing.lago_client import LagoAPIError, LagoUnavailableError
from apps.billing.payment_gateways.paystack.client import (
    PaystackError,
    PaystackNotConfiguredError,
)
from apps.billing.services.paystack_webhooks import handle_paystack_webhook

logger = logging.getLogger(__name__)

router = Router(tags=["paystack-callback"])


@router.get("/paystack/callback", auth=None)
async def paystack_callback(request, reference: str = "", trxref: str = ""):
    base = (getattr(settings, "FRONTEND_URL", "") or "").rstrip("/")
    params = {"checkout": "return"}
    ref = reference or trxref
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
        return HttpResponseRedirect(path)
    return HttpResponseRedirect(f"{base}{path}")

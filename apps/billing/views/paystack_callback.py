"""Where the payment page sends the customer back, with server-side reconciliation.

The address shows in the customer's browser, so it names no payment provider.
"""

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

router = Router(tags=["billing"])


@router.get("/payments/return", auth=None)
async def payment_return(request, reference: str = "", trxref: str = ""):
    return await _return_to_billing(reference or trxref)


# Checkouts started before the rename still come back here.
@router.get("/paystack/callback", auth=None, include_in_schema=False)
async def legacy_payment_return(request, reference: str = "", trxref: str = ""):
    return await _return_to_billing(reference or trxref)


async def _return_to_billing(ref: str):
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
        return HttpResponseRedirect(path)
    return HttpResponseRedirect(f"{base}{path}")

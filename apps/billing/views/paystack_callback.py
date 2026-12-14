"""Where the payment page sends the customer back, with server-side reconciliation.

The address shows in the customer's browser, so it names no payment provider.
"""

from django.http import HttpResponseRedirect
from ninja import Router

from apps.billing.services.operations import PaymentReturnService

router = Router(tags=["billing"])


@router.get("/payments/return", auth=None)
async def payment_return(request, reference: str = "", trxref: str = ""):
    url = await PaymentReturnService(reference=reference or trxref).process()
    return HttpResponseRedirect(url)


# Checkouts started before the rename still come back here.
@router.get("/paystack/callback", auth=None, include_in_schema=False)
async def legacy_payment_return(request, reference: str = "", trxref: str = ""):
    url = await PaymentReturnService(reference=reference or trxref).process()
    return HttpResponseRedirect(url)

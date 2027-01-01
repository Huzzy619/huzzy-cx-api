"""Svix operational webhook receiver.

Svix signs operational events (``endpoint.disabled``, attempt failing/exhausted)
with the Standard Webhooks scheme. The body is verified against
``SVIX_OPERATIONAL_WEBHOOK_SECRET`` before anything is trusted. The org is
resolved from the Svix application uid (``org_<id>``).
"""

from ninja import Router

from apps.developer.services.operational import ApplyOperationalEventService

router = Router(tags=["svix-internal"])


@router.post("/operational", response={200: dict}, include_in_schema=False)
async def svix_operational(request):
    """Receive the webhook provider's own alerts, such as an endpoint it switched off
    after repeated failures. The signature is checked first.

    Used by: the webhook delivery provider. Shown as health in Developer > Webhooks
    (/app/developer/webhooks).
    """

    headers = {key.lower(): value for key, value in request.headers.items()}
    return await ApplyOperationalEventService(
        body=request.body, headers=headers
    ).process()

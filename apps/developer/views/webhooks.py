"""Webhook endpoints, deliveries, health and the public event catalog.

Customers manage their endpoints here, in the console or with an API key that
has ``webhooks:manage``. Health and the catalog serve the console only. The delivery
provider's token, portal and name never reach the browser.
"""

from ninja import Router

from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer, require_permission
from apps.developer.catalog import catalog_as_dicts
from apps.developer.schemas import (
    WebhookDeliveryRead,
    WebhookEndpointCreate,
    WebhookEndpointRead,
    WebhookEndpointUpdate,
    WebhookEventCatalog,
    WebhookHealthRead,
    WebhookSecretRead,
    WebhookTestInput,
    WebhookTestSent,
)
from apps.developer.services.webhooks import (
    CreateWebhookEndpointService,
    GetWebhookHealthService,
    SendWebhookTestEventService,
    UpdateWebhookEndpointService,
    WebhookProviderCallService,
)
from apps.developer.utils import require_webhook_manager

router = Router(tags=["developers"], auth=UniversalAuthBearer())
people_only = UniversalAuthBearer(allow_api_keys=False)

ENDPOINTS = "/webhook-endpoints"
ONE_ENDPOINT = ENDPOINTS + "/{endpoint_id}"


@router.get(ENDPOINTS, response=list[WebhookEndpointRead])
@require_permission(Permission.WEBHOOKS_MANAGE)
async def list_endpoints(request):
    """The addresses that receive this organisation's webhooks.

    Used by: web Developer > Webhooks (/app/developer/webhooks); also the public
    API, with an API key.
    """

    return await WebhookProviderCallService(
        auth=request.auth, method="list_endpoints"
    ).process()


@router.post(ENDPOINTS, response={201: WebhookEndpointRead})
@require_permission(Permission.WEBHOOKS_MANAGE)
async def create_endpoint(request, payload: WebhookEndpointCreate):
    """Add an address to receive webhooks.

    Used by: web Developer > Webhooks; also the public API, with an API key.
    """

    endpoint = await CreateWebhookEndpointService(
        auth=request.auth, payload=payload
    ).process()
    return 201, endpoint


@router.patch(ONE_ENDPOINT, response=WebhookEndpointRead)
@require_permission(Permission.WEBHOOKS_MANAGE)
async def update_endpoint(request, endpoint_id: str, payload: WebhookEndpointUpdate):
    """Change a webhook address, its events, or switch it on or off.

    Used by: web Developer > Webhooks; also the public API, with an API key.
    """

    return await UpdateWebhookEndpointService(
        auth=request.auth, endpoint_id=endpoint_id, payload=payload
    ).process()


@router.delete(ONE_ENDPOINT, response={204: None})
@require_permission(Permission.WEBHOOKS_MANAGE)
async def delete_endpoint(request, endpoint_id: str):
    """Delete a webhook address.

    Used by: web Developer > Webhooks; also the public API, with an API key.
    """

    await WebhookProviderCallService(
        auth=request.auth, method="delete_endpoint", endpoint_id=endpoint_id
    ).process()
    return 204, None


@router.get(ONE_ENDPOINT + "/secret", response=WebhookSecretRead)
@require_permission(Permission.WEBHOOKS_MANAGE)
async def get_endpoint_secret(request, endpoint_id: str):
    """The secret used to check that a webhook really came from Kora.

    Used by: web Developer > Webhooks, signing secret; also the public API, with an
    API key.
    """

    secret = await WebhookProviderCallService(
        auth=request.auth, method="endpoint_secret", endpoint_id=endpoint_id
    ).process()
    return {"secret": secret}


@router.post(ONE_ENDPOINT + "/secret/rotate", response=WebhookSecretRead)
@require_permission(Permission.WEBHOOKS_MANAGE)
async def rotate_endpoint_secret(request, endpoint_id: str):
    """Replace the signing secret.

    Used by: web Developer > Webhooks, signing secret; also the public API, with an
    API key.
    """

    secret = await WebhookProviderCallService(
        auth=request.auth, method="rotate_endpoint_secret", endpoint_id=endpoint_id
    ).process()
    return {"secret": secret}


@router.post(ONE_ENDPOINT + "/test", response=WebhookTestSent)
@require_permission(Permission.WEBHOOKS_MANAGE)
async def send_test_event(request, endpoint_id: str, payload: WebhookTestInput):
    """Send an example event to a webhook address.

    Used by: web Developer > Webhooks, Send test; also the public API, with an API
    key.
    """

    return await SendWebhookTestEventService(
        auth=request.auth, endpoint_id=endpoint_id, event_type=payload.event_type
    ).process()


@router.get(ONE_ENDPOINT + "/deliveries", response=list[WebhookDeliveryRead])
@require_permission(Permission.WEBHOOKS_MANAGE)
async def list_deliveries(request, endpoint_id: str):
    """Recent deliveries to a webhook address, and whether each worked.

    Used by: web Developer > Webhooks, deliveries; also the public API, with an API
    key.
    """

    return await WebhookProviderCallService(
        auth=request.auth, method="list_deliveries", endpoint_id=endpoint_id
    ).process()


@router.post(ONE_ENDPOINT + "/deliveries/{message_id}/retry", response={202: None})
@require_permission(Permission.WEBHOOKS_MANAGE)
async def retry_delivery(request, endpoint_id: str, message_id: str):
    """Send one delivery again.

    Used by: web Developer > Webhooks, deliveries; also the public API, with an API
    key.
    """

    await WebhookProviderCallService(
        auth=request.auth,
        method="retry_delivery",
        endpoint_id=endpoint_id,
        message_id=message_id,
    ).process()
    return 202, None


@router.get("/webhook-health", response=WebhookHealthRead, auth=people_only)
async def get_webhook_health(request):
    """Whether webhooks are working, including addresses switched off after repeated
    failures.

    Used by: web Developer > Webhooks.
    """

    await require_webhook_manager(request.auth)
    return await GetWebhookHealthService(
        organisation_id=request.auth.organisation_id
    ).process()


@router.get("/webhook-events", response=WebhookEventCatalog, auth=people_only)
async def list_webhook_events(request):
    """Every event a webhook can receive.

    Used by: web Developer > Webhooks, event picker.
    """

    await require_webhook_manager(request.auth)
    return {"events": catalog_as_dicts()}

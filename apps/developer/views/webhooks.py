"""Webhook endpoints, deliveries, health and the public event catalog.

Customers manage their endpoints here, through our API. The delivery
provider's token, portal and name never reach the browser.
"""

from collections.abc import Callable
from typing import Any
from urllib.parse import urlparse

from asgiref.sync import sync_to_async
from django.conf import settings
from ninja import Router

from apps.common.db import release_db_connection
from apps.common.exceptions import ValidationError
from apps.common.security import UniversalAuthBearer
from apps.developer.catalog import PUBLIC_EVENT_NAMES, catalog_as_dicts
from apps.developer.models import WebhookHealth
from apps.developer.providers import get_webhook_provider, webhooks_configured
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
from apps.developer.services.dispatch import aensure_org_application
from apps.developer.views.keys import _require_key_manager
from apps.organisations.models import Organisation

router = Router(tags=["developers"], auth=UniversalAuthBearer(allow_api_keys=False))

ENDPOINTS = "/webhook-endpoints"
ONE_ENDPOINT = ENDPOINTS + "/{endpoint_id}"


async def _call(request, method: str, **kwargs: Any) -> Any:
    """Run one provider call for the caller's organisation, off the event loop."""

    await _require_key_manager(request.auth)
    provider = get_webhook_provider()  # 503 webhooks_not_configured when unset
    organisation = await Organisation.objects.aget(pk=request.auth.organisation_id)
    app_uid = await aensure_org_application(organisation, provider)
    await release_db_connection()
    action: Callable[..., Any] = getattr(provider, method)
    return await sync_to_async(action, thread_sensitive=False)(
        app_uid=app_uid, **kwargs
    )


def _clean_url(url: str) -> str:
    cleaned = url.strip()
    parsed = urlparse(cleaned)
    allowed = {"https", "http"} if settings.DEBUG else {"https"}
    if parsed.scheme not in allowed or not parsed.netloc:
        raise ValidationError("Enter a full https:// address for the endpoint.")
    return cleaned


def _clean_events(event_types: list[str]) -> list[str]:
    unknown = sorted(set(event_types) - PUBLIC_EVENT_NAMES)
    if unknown:
        raise ValidationError(f"Unknown event: {', '.join(unknown)}.")
    return sorted(set(event_types))


@router.get(ENDPOINTS, response=list[WebhookEndpointRead])
async def list_endpoints(request):
    return await _call(request, "list_endpoints")


@router.post(ENDPOINTS, response={201: WebhookEndpointRead})
async def create_endpoint(request, payload: WebhookEndpointCreate):
    endpoint = await _call(
        request,
        "create_endpoint",
        url=_clean_url(payload.url),
        description=payload.description.strip(),
        event_types=_clean_events(payload.event_types),
    )
    return 201, endpoint


@router.patch(ONE_ENDPOINT, response=WebhookEndpointRead)
async def update_endpoint(request, endpoint_id: str, payload: WebhookEndpointUpdate):
    changes = payload.dict(exclude_unset=True)
    if "url" in changes:
        changes["url"] = _clean_url(changes["url"])
    if "event_types" in changes:
        changes["event_types"] = _clean_events(changes["event_types"] or [])
    if "description" in changes:
        changes["description"] = (changes["description"] or "").strip()
    return await _call(
        request, "update_endpoint", endpoint_id=endpoint_id, changes=changes
    )


@router.delete(ONE_ENDPOINT, response={204: None})
async def delete_endpoint(request, endpoint_id: str):
    await _call(request, "delete_endpoint", endpoint_id=endpoint_id)
    return 204, None


@router.get(ONE_ENDPOINT + "/secret", response=WebhookSecretRead)
async def get_endpoint_secret(request, endpoint_id: str):
    return {"secret": await _call(request, "endpoint_secret", endpoint_id=endpoint_id)}


@router.post(ONE_ENDPOINT + "/secret/rotate", response=WebhookSecretRead)
async def rotate_endpoint_secret(request, endpoint_id: str):
    secret = await _call(request, "rotate_endpoint_secret", endpoint_id=endpoint_id)
    return {"secret": secret}


@router.post(ONE_ENDPOINT + "/test", response=WebhookTestSent)
async def send_test_event(request, endpoint_id: str, payload: WebhookTestInput):
    (event_type,) = _clean_events([payload.event_type])
    message_id = await _call(
        request, "send_test_event", endpoint_id=endpoint_id, event_type=event_type
    )
    return {"message_id": message_id}


@router.get(ONE_ENDPOINT + "/deliveries", response=list[WebhookDeliveryRead])
async def list_deliveries(request, endpoint_id: str):
    return await _call(request, "list_deliveries", endpoint_id=endpoint_id)


@router.post(ONE_ENDPOINT + "/deliveries/{message_id}/retry", response={202: None})
async def retry_delivery(request, endpoint_id: str, message_id: str):
    await _call(
        request, "retry_delivery", endpoint_id=endpoint_id, message_id=message_id
    )
    return 202, None


@router.get("/webhook-health", response=WebhookHealthRead)
async def get_webhook_health(request):
    await _require_key_manager(request.auth)
    health = await WebhookHealth.objects.filter(
        organisation_id=request.auth.organisation_id
    ).afirst()
    configured = webhooks_configured()
    if health is None:
        return {"status": WebhookHealth.Status.HEALTHY, "configured": configured}
    return {
        "status": health.status,
        "configured": configured,
        "endpoint_id": health.endpoint_id,
        "last_event_type": health.last_event_type,
        "last_failure_at": health.last_failure_at,
        "last_disabled_at": health.last_disabled_at,
        "last_message": health.last_message,
    }


@router.get("/webhook-events", response=WebhookEventCatalog)
async def list_webhook_events(request):
    await _require_key_manager(request.auth)
    return {"events": catalog_as_dicts()}

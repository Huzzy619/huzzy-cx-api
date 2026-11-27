"""App Portal session, webhook health and the public event catalog.

The Svix server token never leaves the API. The portal-session route returns
only a short-lived, org-scoped URL the browser can embed.
"""

from asgiref.sync import sync_to_async
from ninja import Router

from apps.common.db import release_db_connection
from apps.common.security import UniversalAuthBearer
from apps.developer.catalog import catalog_as_dicts
from apps.developer.models import WebhookHealth
from apps.developer.providers import get_webhook_provider, webhooks_configured
from apps.developer.schemas import (
    PortalSessionRead,
    WebhookEventCatalog,
    WebhookHealthRead,
)
from apps.developer.services.dispatch import aensure_org_application
from apps.developer.views.keys import _require_key_manager
from apps.organisations.models import Organisation

router = Router(tags=["developers"], auth=UniversalAuthBearer(allow_api_keys=False))

PORTAL_SESSION_SECONDS = 3600


@router.post("/svix/portal-session", response=PortalSessionRead)
async def create_portal_session(request):
    await _require_key_manager(request.auth)
    provider = get_webhook_provider()  # 503 svix_not_configured when unset
    organisation = await Organisation.objects.aget(pk=request.auth.organisation_id)
    app_uid = await aensure_org_application(organisation, provider)
    await release_db_connection()
    session = await sync_to_async(provider.portal_session, thread_sensitive=False)(
        app_uid=app_uid, expiry_seconds=PORTAL_SESSION_SECONDS
    )
    return {"url": session.url, "expires_in_seconds": session.expires_in_seconds}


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

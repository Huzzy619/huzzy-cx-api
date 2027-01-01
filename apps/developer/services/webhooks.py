"""Customer webhook endpoint management through the delivery provider.

Each provider call checks the caller may manage webhooks, then runs off the event
loop with the database connection handed back first.
"""

from collections.abc import Callable
from typing import Any
from urllib.parse import urlparse

from asgiref.sync import sync_to_async
from django.conf import settings

from apps.common.base_service import BaseService
from apps.common.db import release_db_connection
from apps.common.exceptions import ValidationError
from apps.common.security import SecurityContext
from apps.developer.catalog import PUBLIC_EVENT_NAMES
from apps.developer.models import WebhookHealth
from apps.developer.providers import get_webhook_provider, webhooks_configured
from apps.developer.repositories import webhook_health_repository
from apps.developer.schemas import (
    WebhookEndpointCreate,
    WebhookEndpointUpdate,
)
from apps.developer.services.dispatch import aensure_org_application
from apps.developer.utils import require_webhook_manager
from apps.organisations.repositories import organisation_repository


async def _call(auth: SecurityContext, method: str, **kwargs: Any) -> Any:
    """Run one provider call for the caller's organisation, off the event loop."""

    await require_webhook_manager(auth)
    provider = get_webhook_provider()  # 503 webhooks_not_configured when unset
    organisation = await organisation_repository.aget(pk=auth.organisation_id)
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


class WebhookProviderCallService(BaseService):
    """One provider call (``list_endpoints``, ``delete_endpoint``, ...) as is."""

    def __init__(self, *, auth: SecurityContext, method: str, **params: Any):
        self.auth = auth
        self.method = method
        self.params = params

    async def process(self, *args: Any, **kwargs: Any) -> Any:
        return await _call(self.auth, self.method, **self.params)


class CreateWebhookEndpointService(BaseService):
    def __init__(self, *, auth: SecurityContext, payload: WebhookEndpointCreate):
        self.auth = auth
        self.payload = payload

    async def process(self, *args: Any, **kwargs: Any) -> Any:
        payload = self.payload
        return await _call(
            self.auth,
            "create_endpoint",
            url=_clean_url(payload.url),
            description=payload.description.strip(),
            event_types=_clean_events(payload.event_types),
        )


class UpdateWebhookEndpointService(BaseService):
    def __init__(
        self,
        *,
        auth: SecurityContext,
        endpoint_id: str,
        payload: WebhookEndpointUpdate,
    ):
        self.auth = auth
        self.endpoint_id = endpoint_id
        self.payload = payload

    async def process(self, *args: Any, **kwargs: Any) -> Any:
        changes = self.payload.dict(exclude_unset=True)
        if "url" in changes:
            changes["url"] = _clean_url(changes["url"])
        if "event_types" in changes:
            changes["event_types"] = _clean_events(changes["event_types"] or [])
        if "description" in changes:
            changes["description"] = (changes["description"] or "").strip()

        return await _call(
            self.auth, "update_endpoint", endpoint_id=self.endpoint_id, changes=changes
        )


class SendWebhookTestEventService(BaseService):
    def __init__(self, *, auth: SecurityContext, endpoint_id: str, event_type: str):
        self.auth = auth
        self.endpoint_id = endpoint_id
        self.event_type = event_type

    async def process(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        (event_type,) = _clean_events([self.event_type])
        message_id = await _call(
            self.auth,
            "send_test_event",
            endpoint_id=self.endpoint_id,
            event_type=event_type,
        )
        return {"message_id": message_id}


class GetWebhookHealthService(BaseService):
    def __init__(self, *, organisation_id):
        self.organisation_id = organisation_id

    async def process(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        health = await webhook_health_repository.for_organisation(self.organisation_id)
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

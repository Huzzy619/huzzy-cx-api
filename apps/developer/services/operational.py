"""Svix operational events: verify the signature, then update ``WebhookHealth``.

Svix signs operational events (``endpoint.disabled``, attempt failing/exhausted)
with the Standard Webhooks scheme. The body is verified against
``SVIX_OPERATIONAL_WEBHOOK_SECRET`` before anything is trusted. The org is
resolved from the Svix application uid (``org_<id>``).
"""

import json
import logging
from typing import Any
from uuid import UUID

from django.conf import settings
from django.utils import timezone
from ninja.errors import HttpError

from apps.common.base_service import BaseService
from apps.common.db import atomic_core
from apps.developer.models import WebhookHealth
from apps.developer.repositories import webhook_health_repository
from apps.organisations.models import Organisation
from apps.organisations.repositories import organisation_repository

logger = logging.getLogger(__name__)

_DEGRADING = {"message.attempt.failing", "message.attempt.exhausted"}
_RECOVERING = {"message.attempt.recovered", "endpoint.enabled"}


def verify_operational_payload(body: bytes, headers: dict[str, str]) -> dict[str, Any]:
    """Return the parsed event, or raise ``HttpError`` (401/503)."""

    secret = getattr(settings, "SVIX_OPERATIONAL_WEBHOOK_SECRET", "")
    if not secret:
        raise HttpError(503, "Webhook status updates are not set up.")

    from svix.webhooks import Webhook, WebhookVerificationError

    try:
        Webhook(secret).verify(body, headers)
    except WebhookVerificationError as exc:
        raise HttpError(401, "Invalid webhook signature.") from exc

    try:
        event = json.loads(body)
    except ValueError as exc:
        raise HttpError(400, "Malformed payload.") from exc

    if not isinstance(event, dict):
        raise HttpError(400, "Malformed payload.")

    return event


def _organisation_for(app_uid: str) -> Organisation | None:
    if not app_uid:
        return None

    organisation = organisation_repository.by_svix_app_uid(app_uid)
    if organisation is not None:
        return organisation

    if app_uid.startswith("org_"):
        try:
            org_id = UUID(app_uid.removeprefix("org_"))
        except ValueError:
            return None
        return organisation_repository.filter_first(pk=org_id)

    return None


@atomic_core
def apply_operational_event(event: dict[str, Any]) -> bool:
    """Update ``WebhookHealth`` from one operational event. Returns True if applied."""

    event_type = str(event.get("type") or "")
    data_raw = event.get("data")
    data = data_raw if isinstance(data_raw, dict) else {}
    organisation = _organisation_for(str(data.get("appUid") or ""))
    if organisation is None:
        logger.info("svix operational event for unknown app type=%s", event_type)
        return False

    health = webhook_health_repository.lock_or_create(organisation)
    now = timezone.now()
    endpoint_id = str(data.get("endpointId") or "")
    health.last_event_type = event_type[:60]

    if endpoint_id:
        health.endpoint_id = endpoint_id[:100]

    if event_type == "endpoint.disabled":
        health.status = WebhookHealth.Status.DISABLED
        health.last_disabled_at = now
        health.last_failure_at = now
        health.last_message = "Endpoint disabled after repeated delivery failures."

        logger.error(
            "svix endpoint disabled organisation_id=%s endpoint_id=%s",
            organisation.id,
            endpoint_id,
        )
    elif event_type in _DEGRADING:
        if health.status != WebhookHealth.Status.DISABLED:
            health.status = WebhookHealth.Status.DEGRADED

        health.last_failure_at = now
        health.last_message = (
            "Deliveries are failing."
            if event_type == "message.attempt.failing"
            else "A delivery exhausted all retries."
        )

        logger.warning(
            "svix delivery %s organisation_id=%s endpoint_id=%s",
            event_type,
            organisation.id,
            endpoint_id,
        )
    elif event_type in _RECOVERING:
        health.status = WebhookHealth.Status.HEALTHY
        health.last_message = ""
    else:
        # Informational events (endpoint.created, updated...) change nothing.
        health.save(update_fields=["last_event_type", "endpoint_id", "updated_at"])
        return True

    health.save()
    return True


class ApplyOperationalEventService(BaseService):
    def __init__(self, *, body: bytes, headers: dict[str, str]):
        self.body = body
        self.headers = headers

    async def process(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        event = verify_operational_payload(self.body, self.headers)
        applied = await apply_operational_event(event)
        return {"ok": True, "applied": applied}

"""Outbound webhook dispatch from outbox envelopes.

One outbox event produces at most one Svix message. The outbox ``event_id`` is
the Svix ``eventId`` and the ``Idempotency-Key``, so redelivery of the same
outbox event (publisher republish, Celery retry, duplicate drain) is collapsed
both locally (``WebhookSendAudit``) and by Svix.
"""

import logging
from typing import Any

from asgiref.sync import sync_to_async

from apps.billing.models import BillingCustomerLink
from apps.billing.services.plans.entitlements import plan_allows
from apps.common.db import release_db_connection
from apps.developer.catalog import public_event_type, public_payload
from apps.developer.models import WebhookSendAudit
from apps.developer.ports import WebhookDispatcher
from apps.organisations.models import Organisation

logger = logging.getLogger(__name__)


def ensure_org_application(
    organisation: Organisation, provider: WebhookDispatcher
) -> str:
    """Provision the org's Svix Application once; returns the app uid."""

    uid = organisation.webhook_app_uid
    if organisation.svix_app_uid != uid:
        provider.ensure_application(uid=uid, name=organisation.name)
        organisation.svix_app_uid = uid
        organisation.save(update_fields=["svix_app_uid", "updated_at"])

    return uid


async def aensure_org_application(
    organisation: Organisation, provider: WebhookDispatcher
) -> str:
    """Async form of ``ensure_org_application``; the Svix call runs off-loop."""

    uid = organisation.webhook_app_uid
    if organisation.svix_app_uid != uid:
        await release_db_connection()
        await sync_to_async(provider.ensure_application, thread_sensitive=False)(
            uid=uid, name=organisation.name
        )
        organisation.svix_app_uid = uid
        await organisation.asave(update_fields=["svix_app_uid", "updated_at"])

    return uid


def dispatch_envelope(
    envelope: dict[str, Any], *, provider: WebhookDispatcher
) -> WebhookSendAudit | None:
    """Send the public form of ``envelope`` to Svix. Returns the audit row.

    Returns ``None`` when the event is not part of the public catalog.
    Raises on provider failure after recording a FAILED audit so the caller
    (the Celery task) can retry.
    """

    public_type = public_event_type(str(envelope.get("event_type") or ""))
    if public_type is None:
        return None

    event_id = str(envelope["event_id"])

    plan_code = (
        BillingCustomerLink.objects.filter(organisation_id=envelope["organisation_id"])
        .values_list("plan_code", flat=True)
        .first()
    )
    if not plan_allows(plan_code=plan_code, entitlement="webhooks"):
        logger.info(
            "Skipping customer webhook for plan without entitlement organisation_id=%s",
            envelope["organisation_id"],
        )
        return None

    existing = WebhookSendAudit.objects.filter(outbox_id=event_id).first()
    if existing is not None and existing.status == WebhookSendAudit.Status.SENT:
        return existing

    organisation = Organisation.objects.get(pk=envelope["organisation_id"])

    try:
        app_uid = ensure_org_application(organisation, provider)
        sent = provider.create_message(
            app_uid=app_uid,
            event_type=public_type,
            payload=public_payload(envelope, public_type),
            event_id=event_id,
            idempotency_key=event_id,
        )
    except Exception as exc:
        audit, created = WebhookSendAudit.objects.get_or_create(
            outbox_id=event_id,
            defaults={
                "organisation": organisation,
                "event_type": public_type,
                "idempotency_key": event_id,
                "status": WebhookSendAudit.Status.FAILED,
                "last_error": f"{type(exc).__name__}: {exc}"[:2000],
            },
        )

        if not created:
            audit.attempts += 1
            audit.status = WebhookSendAudit.Status.FAILED
            audit.last_error = f"{type(exc).__name__}: {exc}"[:2000]
            audit.save(update_fields=["attempts", "status", "last_error", "updated_at"])

        raise

    audit, created = WebhookSendAudit.objects.update_or_create(
        outbox_id=event_id,
        defaults={
            "organisation": organisation,
            "event_type": public_type,
            "idempotency_key": event_id,
            "svix_msg_id": sent.message_id,
            "status": WebhookSendAudit.Status.SENT,
            "last_error": "",
        },
    )

    return audit

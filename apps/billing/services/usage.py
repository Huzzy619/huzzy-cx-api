"""Emit usage to Lago via outbox + push_usage_metric."""

from __future__ import annotations

import logging
import time
from typing import Any
from uuid import UUID

from django.utils import timezone

from apps.billing.lago_client import LagoAPIError, LagoClient, lago_configured
from apps.billing.models import BillingCustomerLink, UsageEmissionAudit
from apps.common.db import atomic_core
from apps.common.outbox import write_outbox_event
from apps.organisations.models import Organisation

logger = logging.getLogger(__name__)

USAGE_EVENT_TYPE = "billing.usage_recorded"


def build_transaction_id(
    *, metric_code: str, organisation_id, ref: str, day: str | None = None
) -> str:
    day = day or timezone.now().strftime("%Y%m%d")
    safe_ref = str(ref).replace(" ", "_")[:80]
    return f"{metric_code}_{day}_{organisation_id}_{safe_ref}"


@atomic_core
def record_usage(
    *,
    organisation: Organisation,
    metric_code: str,
    properties: dict[str, Any] | None = None,
    idempotency_key: str,
    aggregate_id: UUID | None = None,
    ref: str = "",
) -> UsageEmissionAudit:
    """Write audit + outbox row. Never calls Lago in this transaction."""

    audit, created = UsageEmissionAudit.objects.get_or_create(
        organisation=organisation,
        idempotency_key=idempotency_key,
        defaults={
            "metric_code": metric_code,
            "properties": properties or {},
            "status": UsageEmissionAudit.Status.PENDING,
        },
    )
    if not created:
        return audit
    write_outbox_event(
        organisation=organisation,
        aggregate_type="usage_emission",
        aggregate_id=aggregate_id or audit.id,
        event_type=USAGE_EVENT_TYPE,
        payload={
            "idempotency_key": idempotency_key,
            "metric_code": metric_code,
            "properties": properties or {},
            "ref": ref,
            "audit_id": str(audit.id),
        },
        causation_id=idempotency_key,
    )
    return audit


async def _mark(audit: UsageEmissionAudit, status: str, error: str = "") -> None:
    audit.status = status
    audit.last_error = error
    fields = ["status", "last_error", "updated_at"]
    if status == UsageEmissionAudit.Status.ACCEPTED:
        audit.lago_accepted_at = timezone.now()
        fields.append("lago_accepted_at")
    await audit.asave(update_fields=fields)


async def push_usage_metric(*, organisation_id: str, payload: dict) -> None:
    """Deliver one usage event to Lago. Idempotent on UsageEmissionAudit."""

    idempotency_key = str(payload.get("idempotency_key") or "")
    metric_code = str(payload.get("metric_code") or "")
    properties = payload.get("properties") or {}
    if not idempotency_key or not metric_code:
        logger.warning("billing.usage_recorded missing key/code: %s", payload)
        return

    org = await Organisation.objects.filter(id=organisation_id).afirst()
    if org is None:
        return

    audit, _ = await UsageEmissionAudit.objects.aget_or_create(
        organisation=org,
        idempotency_key=idempotency_key,
        defaults={
            "metric_code": metric_code,
            "properties": properties,
            "status": UsageEmissionAudit.Status.PENDING,
        },
    )
    if audit.status == UsageEmissionAudit.Status.ACCEPTED:
        return

    link = await BillingCustomerLink.objects.filter(organisation=org).afirst()
    if link is None:
        await _mark(audit, UsageEmissionAudit.Status.SKIPPED, "No BillingCustomerLink")
        return
    if not lago_configured():
        await _mark(audit, UsageEmissionAudit.Status.SKIPPED, "Lago not configured")
        return

    async with LagoClient() as client:
        try:
            await client.create_event(
                transaction_id=idempotency_key,
                external_subscription_id=link.external_subscription_id,
                code=metric_code,
                timestamp=int(time.time()),
                properties=properties if properties else None,
            )
        except LagoAPIError as exc:
            await _mark(
                audit, UsageEmissionAudit.Status.REJECTED, str(exc.body or exc)[:2000]
            )
            raise

    await _mark(audit, UsageEmissionAudit.Status.ACCEPTED)


@atomic_core
def emit_cloud_sim_usage(
    *,
    organisation: Organisation,
    run_id,
    mode: str,
) -> UsageEmissionAudit:
    """After Cloud sim settle, emit commercial usage event (audit trail)."""

    metric = "cloud_sim_audio_run" if mode == "audio" else "cloud_sim_text_run"
    key = build_transaction_id(
        metric_code=metric, organisation_id=organisation.id, ref=str(run_id)
    )
    return record_usage.sync(
        organisation=organisation,
        metric_code=metric,
        properties={"run_id": str(run_id), "mode": mode},
        idempotency_key=key,
        aggregate_id=run_id if hasattr(run_id, "hex") else None,
        ref=str(run_id),
    )


@atomic_core
def emit_whatsapp_voice_usage(
    *,
    organisation: Organisation,
    call_id: str,
) -> UsageEmissionAudit:
    """After WhatsApp voice settle, emit commercial usage event."""

    metric = "whatsapp_voice_call"
    key = build_transaction_id(
        metric_code=metric, organisation_id=organisation.id, ref=call_id
    )
    return record_usage.sync(
        organisation=organisation,
        metric_code=metric,
        properties={"call_id": call_id},
        idempotency_key=key,
        ref=call_id,
    )

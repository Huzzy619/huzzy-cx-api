"""Shared helpers for campaign dialler modules."""

from typing import Any

from django.conf import settings

from apps.audit.models import record_audit_event
from apps.campaigns.models import CallbackRequest, OutboundCampaign

_CAMPAIGN_EVENT_TYPES = {
    OutboundCampaign.Status.APPROVED: "campaign.approved",
    OutboundCampaign.Status.SCHEDULED: "campaign.scheduled",
    OutboundCampaign.Status.RUNNING: "campaign.started",
    OutboundCampaign.Status.PAUSED: "campaign.paused",
    OutboundCampaign.Status.COMPLETED: "campaign.completed",
    OutboundCampaign.Status.CANCELLED: "campaign.cancelled",
}

_CALLBACK_EVENT_TYPES = {
    CallbackRequest.Status.COMPLETED: "callback.completed",
    CallbackRequest.Status.FAILED: "callback.failed",
    CallbackRequest.Status.CANCELLED: "callback.cancelled",
}


def _setting(name: str, default: Any) -> Any:
    return getattr(settings, name, default)


def _adapter_for_connection(connection):
    from apps.telephony.registry import get_telephony_adapter

    slug = getattr(connection, "provider", "") or settings.TELEPHONY_PROVIDER
    return get_telephony_adapter(slug)


def _audit(
    organisation,
    actor,
    action: str,
    resource,
    metadata: dict | None = None,
    resource_type: str = "campaign",
) -> None:
    actor_type = "user" if actor is not None else "system"
    actor_id = ""

    if actor is not None:
        actor_id = str(
            getattr(actor, "user_id", None) or getattr(actor, "id", "") or ""
        )

    record_audit_event(
        organisation=organisation,
        actor_type=actor_type,
        actor_id=actor_id,
        action=action,
        resource_type=resource_type,
        resource_id=str(getattr(resource, "id", "")) if resource else "",
        metadata=metadata or {},
    )

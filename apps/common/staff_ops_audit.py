"""Audit trail helpers for Django Control Room staff mutations."""

from __future__ import annotations

import logging
from typing import Any

from apps.audit.models import AuditEvent, record_audit_event

logger = logging.getLogger(__name__)


def record_staff_ops_action(
    *,
    request,
    action: str,
    resource_type: str,
    resource_id: str = "",
    organisation=None,
    metadata: dict[str, Any] | None = None,
) -> AuditEvent | None:
    """Record a staff Control Room action.

    When ``organisation`` is known, write an ``AuditEvent``. Always emit a
    structured log line so platform-wide actions (outbox redrive, orphan
    ProviderLogs) are still attributable.
    """

    actor = getattr(request, "user", None)
    actor_id = str(getattr(actor, "pk", "") or "")
    actor_email = str(getattr(actor, "email", "") or "")
    meta = {
        "actor_email": actor_email,
        "path": getattr(request, "path", ""),
        **(metadata or {}),
    }
    logger.info(
        "staff_ops_action action=%s resource_type=%s resource_id=%s "
        "actor_id=%s organisation_id=%s",
        action,
        resource_type,
        resource_id,
        actor_id,
        getattr(organisation, "pk", None),
    )
    if organisation is None:
        return None
    return record_audit_event(
        organisation=organisation,
        actor_type=AuditEvent.ActorType.USER,
        actor_id=actor_id,
        action=action,
        resource_type=resource_type,
        resource_id=str(resource_id),
        metadata=meta,
    )

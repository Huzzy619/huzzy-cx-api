"""Write security audit events."""

import logging

from apps.audit.repositories import security_audit_event_repository
from apps.common.request_meta import RequestMeta

logger = logging.getLogger(__name__)


async def record_security_event(
    *,
    organisation_id,
    actor_id: str,
    action: str,
    meta: RequestMeta,
    resource_type: str = "",
    resource_id: str = "",
    payload: dict | None = None,
) -> None:
    """A failed write is logged, never raised: auditing must not block sign-in."""

    try:
        await security_audit_event_repository.acreate(
            organisation_id=organisation_id,
            actor_id=actor_id,
            action=action,
            ip_address=meta.ip,
            user_agent=meta.user_agent,
            resource_type=resource_type,
            resource_id=resource_id,
            payload=payload or {},
        )
    except Exception:  # noqa: BLE001
        logger.warning("security audit write failed action=%s", action, exc_info=True)

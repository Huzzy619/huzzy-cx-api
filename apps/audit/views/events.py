"""Organisation audit trail read endpoints."""

from ninja import Router
from ninja.errors import HttpError

from apps.audit.models import AuditEvent, SecurityAuditEvent
from apps.audit.schemas import (
    AuditEventPage,
    SecurityAuditEventRead,
    SecurityAuditPage,
)
from apps.audit.utils import actor_labels, page_bounds
from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer, require_permission

router = Router(tags=["audit"], auth=UniversalAuthBearer())


@router.get("/security", response=SecurityAuditPage)
@require_permission(Permission.AUDIT_READ)
async def list_security_audit_events(
    request,
    page: int = 1,
    page_size: int = 20,
):
    """Paginated security / IAM audit trail for the organisation."""

    number, size, offset = page_bounds(page, page_size)
    qs = SecurityAuditEvent.objects.filter(
        organisation_id=request.auth.organisation_id
    ).order_by("-created_at", "-id")
    count = await qs.acount()
    rows = [row async for row in qs[offset : offset + size]]
    labels = await actor_labels({row.actor_id for row in rows})
    for row in rows:
        row._actor_label = labels.get(row.actor_id, row.actor_id or "System")
    return {
        "items": rows,
        "count": count,
        "page": number,
        "page_size": size,
    }


@router.get("/events", response=AuditEventPage)
@require_permission(Permission.AUDIT_READ)
async def list_audit_events(
    request,
    page: int = 1,
    page_size: int = 20,
):
    """Paginated operational audit events (campaigns, config changes, etc.)."""

    number, size, offset = page_bounds(page, page_size)
    qs = AuditEvent.objects.filter(
        organisation_id=request.auth.organisation_id
    ).order_by("-occurred_at", "-id")
    count = await qs.acount()
    rows = [row async for row in qs[offset : offset + size]]
    labels = await actor_labels({row.actor_id for row in rows})
    for row in rows:
        row._actor_label = labels.get(
            row.actor_id,
            row.actor_id or row.actor_type.replace("_", " ").title(),
        )
    return {
        "items": rows,
        "count": count,
        "page": number,
        "page_size": size,
    }


@router.get("/security/export", response=list[SecurityAuditEventRead])
@require_permission(Permission.AUDIT_READ)
async def export_security_audit_events(request):
    """Full security audit export for compliance download (capped)."""

    limit = 1000
    rows = [
        row
        async for row in SecurityAuditEvent.objects.filter(
            organisation_id=request.auth.organisation_id
        ).order_by("-created_at", "-id")[:limit]
    ]
    if len(rows) >= limit:
        raise HttpError(400, "Too many audit events to export in one request.")
    labels = await actor_labels({row.actor_id for row in rows})
    for row in rows:
        row._actor_label = labels.get(row.actor_id, row.actor_id or "System")
    return rows

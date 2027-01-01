"""Organisation audit trail read endpoints."""

from ninja import Router

from apps.audit.schemas import (
    AuditEventPage,
    SecurityAuditEventRead,
    SecurityAuditPage,
)
from apps.audit.services.events import (
    ExportSecurityAuditEventsService,
    ListAuditEventsService,
    ListSecurityAuditEventsService,
)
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
    """Paginated security / IAM audit trail for the organisation.

    Used by: web Settings > Compliance.
    """

    return await ListSecurityAuditEventsService(
        organisation_id=request.auth.organisation_id,
        page=page,
        page_size=page_size,
    ).process()


@router.get("/events", response=AuditEventPage)
@require_permission(Permission.AUDIT_READ)
async def list_audit_events(
    request,
    page: int = 1,
    page_size: int = 20,
):
    """Paginated operational audit events (campaigns, config changes, etc.).

    Used by: web Settings > Compliance and Settings.
    """

    return await ListAuditEventsService(
        organisation_id=request.auth.organisation_id,
        page=page,
        page_size=page_size,
    ).process()


@router.get("/security/export", response=list[SecurityAuditEventRead])
@require_permission(Permission.AUDIT_READ)
async def export_security_audit_events(request):
    """Full security audit export for compliance download (capped).

    Used by: web Settings > Compliance, Export.
    """

    return await ExportSecurityAuditEventsService(
        organisation_id=request.auth.organisation_id
    ).process()

from __future__ import annotations

from apps.audit.models import AuditEvent, SecurityAuditEvent
from apps.common.base_repository import BaseRepository


class AuditEventRepository(BaseRepository[AuditEvent]):
    model = AuditEvent


class SecurityAuditEventRepository(BaseRepository[SecurityAuditEvent]):
    model = SecurityAuditEvent


audit_event_repository = AuditEventRepository()
security_audit_event_repository = SecurityAuditEventRepository()

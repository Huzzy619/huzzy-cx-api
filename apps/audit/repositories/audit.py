from apps.audit.models import AuditEvent, SecurityAuditEvent
from apps.common.base_repository import BaseRepository


class AuditEventRepository(BaseRepository[AuditEvent]):
    model = AuditEvent

    async def apage_for_organisation(
        self, organisation_id, *, offset: int, size: int
    ) -> tuple[int, list[AuditEvent]]:
        qs = self.filter(organisation_id=organisation_id).order_by(
            "-occurred_at", "-id"
        )
        count = await qs.acount()
        rows = [row async for row in qs[offset : offset + size]]
        return count, rows


class SecurityAuditEventRepository(BaseRepository[SecurityAuditEvent]):
    model = SecurityAuditEvent

    def _for_organisation(self, organisation_id):
        return self.filter(organisation_id=organisation_id).order_by(
            "-created_at", "-id"
        )

    async def apage_for_organisation(
        self, organisation_id, *, offset: int, size: int
    ) -> tuple[int, list[SecurityAuditEvent]]:
        qs = self._for_organisation(organisation_id)
        count = await qs.acount()
        rows = [row async for row in qs[offset : offset + size]]
        return count, rows

    async def alatest_for_organisation(
        self, organisation_id, *, limit: int
    ) -> list[SecurityAuditEvent]:
        return [row async for row in self._for_organisation(organisation_id)[:limit]]


audit_event_repository = AuditEventRepository()
security_audit_event_repository = SecurityAuditEventRepository()

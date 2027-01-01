"""Database access for the audit log and the security audit log."""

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

    async def search(
        self,
        organisation_id,
        *,
        since,
        until,
        action: str = "",
        resource_type: str = "",
        actor_id: str = "",
        limit: int = 50,
    ) -> list[AuditEvent]:
        """The organisation's events in a time range, newest first, filtered
        by action (contains), resource type and actor when given."""

        qs = self.filter(
            organisation_id=organisation_id,
            occurred_at__gte=since,
            occurred_at__lt=until,
        )

        if action:
            qs = qs.filter(action__icontains=action)
        if resource_type:
            qs = qs.filter(resource_type=resource_type)
        if actor_id:
            qs = qs.filter(actor_id=actor_id)

        return [row async for row in qs.order_by("-occurred_at", "-id")[:limit]]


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

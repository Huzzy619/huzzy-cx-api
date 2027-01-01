"""Organisation audit trail reads."""

from typing import Any
from uuid import UUID

from ninja.errors import HttpError

from apps.audit.repositories import (
    audit_event_repository,
    security_audit_event_repository,
)
from apps.audit.utils import page_bounds
from apps.common.base_service import BaseService
from apps.identity.repositories import user_repository

SECURITY_EXPORT_LIMIT = 1000


async def actor_labels(actor_ids: set[str]) -> dict[str, str]:
    """Names for the people in audit entries.

    Actors that are not users, such as ``system``, are left out.
    """

    uuids: list[UUID] = []
    for value in actor_ids:
        if not value:
            continue
        try:
            uuids.append(UUID(str(value)))
        except TypeError, ValueError:
            continue

    if not uuids:
        return {}

    labels: dict[str, str] = {}
    for user in await user_repository.alist_names_by_ids(uuids):
        labels[str(user.id)] = (
            (user.full_name or "").strip() or user.email or str(user.id)
        )

    return labels


async def _label_security_rows(rows) -> None:
    labels = await actor_labels({row.actor_id for row in rows})
    for row in rows:
        row._actor_label = labels.get(row.actor_id, row.actor_id or "System")


class ListSecurityAuditEventsService(BaseService):
    def __init__(self, *, organisation_id, page: int, page_size: int):
        self.organisation_id = organisation_id
        self.page = page
        self.page_size = page_size

    async def process(self, *args: Any, **kwargs: Any):
        number, size, offset = page_bounds(self.page, self.page_size)
        count, rows = await security_audit_event_repository.apage_for_organisation(
            self.organisation_id, offset=offset, size=size
        )
        await _label_security_rows(rows)

        return {
            "items": rows,
            "count": count,
            "page": number,
            "page_size": size,
        }


class ListAuditEventsService(BaseService):
    def __init__(self, *, organisation_id, page: int, page_size: int):
        self.organisation_id = organisation_id
        self.page = page
        self.page_size = page_size

    async def process(self, *args: Any, **kwargs: Any):
        number, size, offset = page_bounds(self.page, self.page_size)
        count, rows = await audit_event_repository.apage_for_organisation(
            self.organisation_id, offset=offset, size=size
        )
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


class ExportSecurityAuditEventsService(BaseService):
    def __init__(self, *, organisation_id):
        self.organisation_id = organisation_id

    async def process(self, *args: Any, **kwargs: Any):
        rows = await security_audit_event_repository.alatest_for_organisation(
            self.organisation_id, limit=SECURITY_EXPORT_LIMIT
        )
        if len(rows) >= SECURITY_EXPORT_LIMIT:
            raise HttpError(400, "Too many audit events to export in one request.")

        await _label_security_rows(rows)
        return rows

"""Temporal worker entry for notification delivery."""

from __future__ import annotations

from uuid import UUID

from ninja import Router, Schema
from ninja.errors import HttpError

from apps.common.exceptions import KoraError
from apps.common.org_path import require_body_matches_path
from apps.interactions.permissions import TemporalWorkerAuth
from apps.notifications.services.dispatch import deliver_notification
from apps.notifications.services.providers import ProviderError

router = Router(tags=["notifications-internal"], auth=TemporalWorkerAuth())


class DispatchIn(Schema):
    inbox_item_id: UUID
    organisation_id: UUID


@router.post("/dispatch", response={200: dict})
async def dispatch_inbox(request, payload: DispatchIn):
    require_body_matches_path(request, payload.organisation_id)
    try:
        return await deliver_notification(
            inbox_item_id=payload.inbox_item_id,
            organisation_id=payload.organisation_id,
        )
    except ProviderError as exc:
        raise HttpError(502, str(exc)) from exc
    except KoraError as exc:
        raise HttpError(exc.http_status, exc.message) from exc

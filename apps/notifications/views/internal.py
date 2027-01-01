"""Temporal worker entry for notification delivery."""

from ninja import Router
from ninja.errors import HttpError

from apps.common.exceptions import KoraError
from apps.common.http import kora_http
from apps.common.org_path import require_body_matches_path
from apps.interactions.permissions import TemporalWorkerAuth
from apps.notifications.schemas import DispatchIn
from apps.notifications.services.delivery.dispatch import deliver_notification
from apps.notifications.services.delivery.providers import ProviderError

router = Router(tags=["notifications-internal"], auth=TemporalWorkerAuth())


@router.post("/dispatch", response={200: dict})
async def dispatch_inbox(request, payload: DispatchIn):
    """Deliver one saved notification by email, SMS or push.

    A provider failure is returned as an error, so the workflow tries again.

    Used by: the Temporal worker's notification workflow.
    """

    require_body_matches_path(request, payload.organisation_id)
    try:
        return await deliver_notification(
            inbox_item_id=payload.inbox_item_id,
            organisation_id=payload.organisation_id,
        )
    except ProviderError as exc:
        raise HttpError(502, str(exc)) from exc
    except KoraError as exc:
        raise kora_http(exc) from exc

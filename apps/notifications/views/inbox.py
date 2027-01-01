"""Inbox and preferences for the signed-in user."""

from uuid import UUID

from ninja import Router
from ninja.pagination import paginate

from apps.common.pagination import PageEnvelope
from apps.common.security import UniversalAuthBearer
from apps.notifications.schemas import (
    InboxOut,
    MarkAllReadOut,
    PreferenceIn,
    PreferenceOut,
)
from apps.notifications.services.inbox import (
    GetPreferencesService,
    ListInboxService,
    MarkAllReadService,
    MarkReadService,
    UpdatePreferencesService,
)

router = Router(tags=["notifications"], auth=UniversalAuthBearer())


@router.get("/preferences", response=PreferenceOut)
async def get_preferences(request):
    """Which notifications the person gets, and how.

    Used by: web Settings > Security, Notifications; mobile Settings >
    Notifications.
    """

    return await GetPreferencesService(
        organisation_id=request.auth.organisation_id,
        user_id=request.auth.user_id,
    ).process()


@router.put("/preferences", response=PreferenceOut)
async def put_preferences(request, payload: PreferenceIn):
    """Save which notifications the person gets, and how.

    Used by: web Settings > Security, Notifications; mobile Settings >
    Notifications.
    """

    return await UpdatePreferencesService(
        organisation_id=request.auth.organisation_id,
        user_id=request.auth.user_id,
        payload=payload,
    ).process()


@router.get("", response=list[InboxOut])
@paginate(PageEnvelope)
async def list_notifications(request):
    """The signed-in person's notifications, newest first.

    Used by: web Notifications (/app/notifications) and the bell menu; mobile
    Alerts.
    """

    return await ListInboxService(
        organisation_id=request.auth.organisation_id,
        user_id=request.auth.user_id,
    ).process()


@router.post("/read-all", response=MarkAllReadOut)
async def mark_all_read(request):
    """Mark every unread item of the signed-in user read; returns how many changed.

    Used by: web Notifications and the bell menu; mobile Alerts.
    """

    return await MarkAllReadService(
        organisation_id=request.auth.organisation_id,
        user_id=request.auth.user_id,
    ).process()


@router.post("/{item_id}/read", response=InboxOut)
async def mark_read(request, item_id: UUID):
    """Mark one notification read.

    Used by: web bell menu; mobile Alerts and push actions.
    """

    return await MarkReadService(
        organisation_id=request.auth.organisation_id,
        user_id=request.auth.user_id,
        item_id=item_id,
    ).process()

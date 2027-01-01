"""Inbox and notification preferences for the signed-in user."""

from typing import Any

from django.utils import timezone

from apps.common.base_service import BaseService
from apps.common.exceptions import NotFoundError
from apps.common.http import kora_http
from apps.notifications.repositories import (
    notification_inbox_item_repository,
    notification_preference_repository,
    push_device_repository,
)
from apps.notifications.schemas import PreferenceIn
from apps.notifications.utils import parse_quiet_clock, preference_out


class GetPreferencesService(BaseService):
    def __init__(self, *, organisation_id, user_id):
        self.organisation_id = organisation_id
        self.user_id = user_id

    async def process(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        row = await notification_preference_repository.afor_user(
            organisation_id=self.organisation_id, user_id=self.user_id
        )
        # Web shows "No mobile devices registered" when the count is 0.
        push_devices = await push_device_repository.acount_live_for_user(self.user_id)
        return preference_out(row, push_devices)


class UpdatePreferencesService(BaseService):
    def __init__(self, *, organisation_id, user_id, payload: PreferenceIn):
        self.organisation_id = organisation_id
        self.user_id = user_id
        self.payload = payload

    async def process(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        payload = self.payload
        row = await notification_preference_repository.aupsert(
            organisation_id=self.organisation_id,
            user_id=self.user_id,
            defaults={
                "sms_opt_out": payload.sms_opt_out,
                "email_opt_out": payload.email_opt_out,
                **{
                    field: value
                    for field, value in (
                        ("push_opt_out", payload.push_opt_out),
                        ("lock_screen_details", payload.lock_screen_details),
                        ("queue_live_activity", payload.queue_live_activity),
                    )
                    if value is not None
                },
                "quiet_start": parse_quiet_clock(payload.quiet_start),
                "quiet_end": parse_quiet_clock(payload.quiet_end),
            },
        )

        push_devices = await push_device_repository.acount_live_for_user(self.user_id)

        return preference_out(row, push_devices)


class ListInboxService(BaseService):
    def __init__(self, *, organisation_id, user_id):
        self.organisation_id = organisation_id
        self.user_id = user_id

    async def process(self, *args: Any, **kwargs: Any):
        """A lazy QuerySet, so the view can paginate it."""

        return notification_inbox_item_repository.unexpired_for_user(
            organisation_id=self.organisation_id, user_id=self.user_id
        )


class MarkAllReadService(BaseService):
    def __init__(self, *, organisation_id, user_id):
        self.organisation_id = organisation_id
        self.user_id = user_id

    async def process(self, *args: Any, **kwargs: Any) -> dict[str, int]:
        marked = await notification_inbox_item_repository.amark_all_read(
            organisation_id=self.organisation_id, user_id=self.user_id
        )
        return {"marked": marked}


class MarkReadService(BaseService):
    def __init__(self, *, organisation_id, user_id, item_id):
        self.organisation_id = organisation_id
        self.user_id = user_id
        self.item_id = item_id

    async def process(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        row = await notification_inbox_item_repository.aowned_item(
            organisation_id=self.organisation_id,
            user_id=self.user_id,
            item_id=self.item_id,
        )
        if row is None:
            raise kora_http(NotFoundError("Notification not found."))

        if row.read_at is None:
            row.read_at = timezone.now()
            await row.asave(update_fields=["read_at", "updated_at"])

        return {
            "id": row.id,
            "title": row.title,
            "body": row.body,
            "payload": row.payload,
            "read_at": row.read_at,
            "created_at": row.created_at,
        }

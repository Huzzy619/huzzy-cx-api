"""Database access for push devices, live queue cards and preferences."""

from django.db.models import QuerySet
from django.utils import timezone

from apps.common.base_repository import BaseRepository
from apps.notifications.models import (
    NotificationInboxItem,
    NotificationPreference,
    PushDevice,
    QueueLiveActivity,
)


class PushDeviceRepository(BaseRepository[PushDevice]):
    model = PushDevice

    async def aregister(
        self, *, device_session_id, token_kind: str, defaults: dict
    ) -> PushDevice:
        row, _created = await self.model.objects.aupdate_or_create(
            device_session_id=device_session_id,
            token_kind=token_kind,
            defaults=defaults,
        )
        return row

    async def adisable_token_elsewhere(
        self, *, token: str, token_kind: str, keep_pk
    ) -> int:
        return await (
            self.filter(token=token, token_kind=token_kind)
            .exclude(pk=keep_pk)
            .aupdate(enabled=False)
        )

    async def adisable_for_session(self, *, device_session_id, user_id) -> int:
        return await self.filter(
            device_session_id=device_session_id, user_id=user_id
        ).aupdate(enabled=False)

    async def acount_live_for_user(self, user_id) -> int:
        return await self.filter(
            user_id=user_id,
            enabled=True,
            device_session__revoked_at__isnull=True,
        ).acount()


class QueueLiveActivityRepository(BaseRepository[QueueLiveActivity]):
    model = QueueLiveActivity

    async def afor_user(self, *, activity_id, user_id) -> QueueLiveActivity | None:
        return await self.afilter_first(pk=activity_id, user_id=user_id)


class NotificationPreferenceRepository(BaseRepository[NotificationPreference]):
    model = NotificationPreference

    async def afor_user(
        self, *, organisation_id, user_id
    ) -> NotificationPreference | None:
        return await self.afilter_first(
            organisation_id=organisation_id, user_id=user_id
        )

    async def aupsert(
        self, *, organisation_id, user_id, defaults: dict
    ) -> NotificationPreference:
        row, _created = await self.model.objects.aupdate_or_create(
            organisation_id=organisation_id,
            user_id=user_id,
            defaults=defaults,
        )
        return row


class NotificationInboxItemRepository(BaseRepository[NotificationInboxItem]):
    model = NotificationInboxItem

    def owned(self, *, organisation_id, user_id) -> QuerySet[NotificationInboxItem]:
        return self.filter(organisation_id=organisation_id, user_id=user_id)

    def unexpired_for_user(
        self, *, organisation_id, user_id
    ) -> QuerySet[NotificationInboxItem]:
        """Lazy QuerySet so the view can paginate it."""

        return (
            self.owned(organisation_id=organisation_id, user_id=user_id)
            .filter(expires_at__gt=timezone.now())
            .order_by("-created_at", "id")
        )

    async def amark_all_read(self, *, organisation_id, user_id) -> int:
        return await (
            self.owned(organisation_id=organisation_id, user_id=user_id)
            .filter(read_at__isnull=True)
            .aupdate(read_at=timezone.now(), updated_at=timezone.now())
        )

    async def aowned_item(
        self, *, organisation_id, user_id, item_id
    ) -> NotificationInboxItem | None:
        return (
            await self.owned(organisation_id=organisation_id, user_id=user_id)
            .filter(pk=item_id)
            .afirst()
        )


push_device_repository = PushDeviceRepository()
queue_live_activity_repository = QueueLiveActivityRepository()
notification_preference_repository = NotificationPreferenceRepository()
notification_inbox_item_repository = NotificationInboxItemRepository()

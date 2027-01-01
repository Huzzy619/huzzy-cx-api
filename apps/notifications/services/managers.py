"""Tell a workspace's owners and admins that something needs fixing."""

import logging
from datetime import timedelta

from django.utils import timezone

from apps.identity.models import OrganisationMembership
from apps.notifications.models import NotificationInboxItem
from apps.notifications.services.delivery.dispatch import deliver_notification

logger = logging.getLogger(__name__)


async def notify_managers(
    *, organisation_id, title: str, body: str, event_type: str
) -> None:
    Role = OrganisationMembership.Role
    users = OrganisationMembership.objects.filter(
        organisation_id=organisation_id,
        role__in=[Role.OWNER, Role.ADMIN],
        status=OrganisationMembership.Status.ACTIVE,
    ).values_list("user_id", flat=True)
    async for user_id in users:
        item = await NotificationInboxItem.objects.acreate(
            organisation_id=organisation_id,
            user_id=user_id,
            title=title,
            body=body,
            payload={"event_type": event_type},
            expires_at=timezone.now() + timedelta(days=7),
        )
        try:
            await deliver_notification(
                inbox_item_id=item.id, organisation_id=organisation_id
            )
        except Exception:  # noqa: BLE001 - the inbox item is already there
            logger.warning("notice not pushed item=%s", item.id)

"""Stop using a CRM that refuses the sign-in, and tell people once."""

from apps.connections.models import CrmConnection
from apps.notifications.services.managers import notify_managers


async def mark_broken(connection: CrmConnection, error: str) -> None:
    first = await CrmConnection.objects.filter(
        pk=connection.pk, status=CrmConnection.Status.CONNECTED
    ).aupdate(status=CrmConnection.Status.ERROR, last_error=error[:255])
    if first:
        name = connection.get_provider_display()
        await notify_managers(
            organisation_id=connection.organisation_id,
            title=f"{name} needs you to sign in again",
            body=f"{error} Conversations are saved and will be added once it's fixed.",
            event_type="crm.needs_attention",
        )

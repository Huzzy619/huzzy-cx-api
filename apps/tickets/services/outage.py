"""Tell owners and admins once when the help desk stops accepting tickets."""

from apps.notifications.services.managers import notify_managers
from apps.tickets.models import HelpDeskConnection


async def mark_broken(connection, error: str) -> None:
    """Stop using the connection until someone fixes it, and tell people once."""

    first = await HelpDeskConnection.objects.filter(
        pk=connection.pk, status=HelpDeskConnection.Status.CONNECTED
    ).aupdate(status=HelpDeskConnection.Status.ERROR, last_error=error[:255])
    if first:
        await notify_outage(connection, error)


async def notify_outage(connection, error: str) -> None:
    await notify_managers(
        organisation_id=connection.organisation_id,
        title=f"Tickets aren't reaching {connection.get_provider_display()}",
        body=f"{error} New tickets are saved and will be sent once it's fixed.",
        event_type="help_desk.needs_attention",
    )

"""Send tickets to the help desks businesses have connected, and follow them."""

from asgiref.sync import async_to_sync

from apps.common.tasks import shared_task


@shared_task(
    name="workers.ticket_tasks.send_ticket",
    acks_late=True,
    reject_on_worker_lost=True,
)
def send_ticket(ticket_id: str) -> str:
    from apps.tickets.services.delivery import deliver_ticket

    return async_to_sync(deliver_ticket)(ticket_id)


@shared_task(name="workers.ticket_tasks.send_due_tickets")
def send_due_tickets() -> int:
    from apps.tickets.services.delivery import due_tickets

    ticket_ids = async_to_sync(due_tickets)()
    for ticket_id in ticket_ids:
        send_ticket.delay(ticket_id)

    return len(ticket_ids)


@shared_task(name="workers.ticket_tasks.follow_help_desk")
def follow_help_desk(connection_id: str) -> str:
    from apps.tickets.services.following import follow_help_desk as follow

    return async_to_sync(follow)(connection_id)


@shared_task(name="workers.ticket_tasks.follow_help_desks")
def follow_help_desks() -> int:
    from apps.tickets.services.following import followed_help_desks

    connection_ids = async_to_sync(followed_help_desks)()
    for connection_id in connection_ids:
        # Dropped if it waits too long: the next round covers it.
        follow_help_desk.apply_async((connection_id,), expires=240)

    return len(connection_ids)

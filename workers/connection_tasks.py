"""Keep businesses' own CRMs and Kora in step."""

from asgiref.sync import async_to_sync

from apps.common.tasks import shared_task


@shared_task(name="workers.connection_tasks.read_people")
def read_people(connection_id: str) -> str:
    from apps.common.cache import cache
    from apps.connections.services.people import read_people as read

    # One reader per CRM. The lock outlasts the task's own time limit.
    lock = f"crm-read:{connection_id}"
    if not cache.add(lock, 1, timeout=330):
        return "already_reading"

    try:
        result = async_to_sync(read)(connection_id)
    finally:
        cache.delete(lock)

    if result == "more":
        read_people.delay(connection_id)

    return result


@shared_task(name="workers.connection_tasks.read_everyones_people")
def read_everyones_people() -> int:
    from apps.connections.services.people import connections_to_read

    connection_ids = async_to_sync(connections_to_read)()
    for connection_id in connection_ids:
        # Dropped if it waits too long: the next round covers it.
        read_people.apply_async((connection_id,), expires=240)

    return len(connection_ids)


@shared_task(
    name="workers.connection_tasks.add_conversation",
    acks_late=True,
    reject_on_worker_lost=True,
)
def add_conversation(record_id: str) -> str:
    from apps.connections.services.conversations import add_to_crm

    return async_to_sync(add_to_crm)(record_id)


@shared_task(name="workers.connection_tasks.add_due_conversations")
def add_due_conversations() -> int:
    from apps.connections.services.conversations import due_records

    record_ids = async_to_sync(due_records)()
    for record_id in record_ids:
        add_conversation.delay(record_id)

    return len(record_ids)

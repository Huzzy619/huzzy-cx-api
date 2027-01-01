"""What the CRM settings screen shows."""

from apps.common.phone import normalise_phone
from apps.connections.models import CrmConnection, CrmPerson, CrmRecord
from apps.connections.providers import PROVIDERS
from apps.connections.services.recognition import customer_number

Status = CrmRecord.Status

NEEDS_YOU = [Status.SEVERAL, Status.FAILED, Status.CHECK]


async def crm_state(organisation_id) -> dict:
    connection = await CrmConnection.objects.filter(
        organisation_id=organisation_id
    ).afirst()
    return {
        "crm": await _shown(connection) if connection else None,
        "ready": [name for name, crm in PROVIDERS.items() if crm.is_ready()],
    }


async def _shown(connection: CrmConnection) -> dict:
    return {
        "provider": connection.provider,
        "account_name": connection.account_name,
        "status": connection.status,
        "last_error": connection.last_error,
        "log_conversations": connection.log_conversations,
        "add_new_people": connection.add_new_people,
        "people": await connection.people.acount(),
        "still_reading": connection.read_to is None,
        "read_to": connection.read_to,
        "last_logged_at": connection.last_logged_at,
        "needs_you": await connection.records.filter(status__in=NEEDS_YOU).acount(),
    }


async def recent_records(organisation_id, *, needs_you: bool, limit: int = 50) -> list:
    rows = CrmRecord.objects.filter(organisation_id=organisation_id)

    if needs_you:
        rows = rows.filter(status__in=NEEDS_YOU)

    rows = rows.select_related("interaction", "person").order_by("-created_at")[:limit]
    return [await _record(row) async for row in rows]


async def _record(row: CrmRecord) -> dict:
    number = customer_number(row.interaction)
    return {
        "id": row.id,
        "interaction_id": row.interaction_id,
        "who": (row.person.name if row.person else "") or number or "Unknown number",
        "channel": row.interaction.channel,
        "status": row.status,
        "error": row.error,
        "created_at": row.created_at,
        "choices": await _choices(row, number) if row.status == Status.SEVERAL else [],
    }


async def _choices(row: CrmRecord, number: str) -> list[CrmPerson]:
    people = CrmPerson.objects.filter(
        connection_id=row.connection_id, phones__contains=[normalise_phone(number)]
    ).order_by("name")[:20]
    return [person async for person in people]

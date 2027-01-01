"""The kinds of ticket a business raises."""

from django.db import IntegrityError

from apps.common.db import atomic_core
from apps.common.exceptions import NotFoundError, ValidationError
from apps.organisations.models import Organisation
from apps.tickets.models import TicketType
from apps.tickets.repositories import ticket_type_repository

MAX_TYPES = 12

# What a new workspace starts with. Owners change these freely.
STARTING_TYPES = (
    {
        "name": "Complaint",
        "when_to_use": "The customer is unhappy with something that happened.",
        "questions": ["When did it happen?", "What would put it right?"],
    },
    {
        "name": "Request",
        "when_to_use": "The customer wants the team to do something for them.",
        "questions": ["What would you like us to do?"],
    },
    {
        "name": "Technical problem",
        "when_to_use": "Something isn't working for the customer.",
        "questions": ["What were you trying to do?", "What did you see instead?"],
    },
)


async def ticket_types(organisation_id) -> list[TicketType]:
    rows = await ticket_type_repository.for_organisation(organisation_id)
    if rows:
        return rows

    await _add_starting_types(organisation_id=organisation_id)
    return await ticket_type_repository.for_organisation(organisation_id)


@atomic_core
def _add_starting_types(*, organisation_id) -> None:
    # The lock stops two first visits from both adding them.
    Organisation.objects.select_for_update().get(pk=organisation_id)

    if TicketType.objects.filter(organisation_id=organisation_id).exists():
        return

    for position, row in enumerate(STARTING_TYPES):
        TicketType.objects.create(
            organisation_id=organisation_id, position=position, **row
        )


async def save_type(*, organisation_id, data: dict, type_id=None) -> TicketType:
    """Add or change a ticket type.

    The name is checked first for a clear message, and the database's unique rule
    catches two people saving at once.
    """

    data = dict(data)
    data["name"] = data["name"].strip()
    if not data["name"]:
        raise ValidationError("Give this ticket type a name.")

    data["questions"] = [q.strip() for q in data["questions"] if q.strip()]
    taken = f"You already have a ticket type called “{data['name']}”."
    same_name = ticket_type_repository.filter(
        organisation_id=organisation_id, name__iexact=data["name"]
    ).exclude(pk=type_id)
    if await same_name.aexists():
        raise ValidationError(taken)

    try:
        if type_id is None:
            existing = await ticket_types(organisation_id)
            if len(existing) >= MAX_TYPES:
                raise ValidationError(f"You can have up to {MAX_TYPES} ticket types.")

            last = max((row.position for row in existing), default=-1)
            return await ticket_type_repository.acreate(
                organisation_id=organisation_id, position=last + 1, **data
            )

        row = await _own(organisation_id, type_id)
        return await ticket_type_repository.aupdate(row, data)
    except IntegrityError as exc:
        raise ValidationError(taken) from exc


async def delete_type(*, organisation_id, type_id) -> None:
    row = await _own(organisation_id, type_id)

    if await ticket_type_repository.acount(organisation_id=organisation_id) == 1:
        raise ValidationError("Keep at least one ticket type.")

    await ticket_type_repository.adelete(pk=row.pk)


async def _own(organisation_id, type_id) -> TicketType:
    row = await ticket_type_repository.afilter_first(
        organisation_id=organisation_id, pk=type_id
    )
    if row is None:
        raise NotFoundError("Ticket type not found.")

    return row

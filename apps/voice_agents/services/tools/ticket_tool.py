"""The voice agent's **Raise a ticket** ability.

The model picks the ticket type and writes what happened. Kora decides
everything else: the customer, the conversation, the reference and where the
ticket goes.
"""

import asyncio
import time

from apps.integrations.models import SupportCase
from apps.tickets.models import TicketType
from apps.tickets.services.raising import NewTicket, raise_ticket
from apps.tickets.services.types import ticket_types

RAISE_TICKET = "raise_ticket"

# How long a caller waits for the help desk before the call carries on.
_WAIT_SECONDS = 3.0
_POLL_SECONDS = 0.3

_WHEN = (
    "Raise a ticket so the team follows up on something you cannot settle "
    "yourself. First ask the questions for the ticket type, one at a time, then "
    "say back what you will send and get a clear yes. Use the caller's own facts "
    "and never invent an answer: write 'Not known' if they don't know. Raise one "
    "ticket per problem. Never include card numbers, PINs or one-time codes."
)
SIMULATED = {
    "status": "raised",
    "simulated": True,
    "reference": "123456",
    "message": (
        "Test run: treat the ticket as raised. Read out the reference one "
        "digit at a time and carry on, as you would on a live call."
    ),
}


async def ticket_tool_spec(*, organisation_id) -> dict:
    types = await ticket_types(organisation_id)
    return {
        "name": RAISE_TICKET,
        "description": f"{_WHEN}\n\nTicket types:\n{_describe(types)}",
        "parameters": {
            "type": "object",
            "properties": {
                "ticket_type": {
                    "type": "string",
                    "enum": [row.name for row in types],
                },
                "subject": {
                    "type": "string",
                    "description": "The problem in under ten words.",
                },
                "description": {
                    "type": "string",
                    "description": "What happened and what the caller wants, "
                    "in two to four plain sentences.",
                },
                "answers": {
                    "type": "array",
                    "description": "The questions you asked and what they said.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "question": {"type": "string"},
                            "answer": {"type": "string"},
                        },
                        "required": ["question", "answer"],
                    },
                },
                "caller_name": {
                    "type": "string",
                    "description": "The caller's name, if they gave it.",
                },
            },
            "required": ["ticket_type", "subject", "description"],
        },
    }


def _describe(types: list[TicketType]) -> str:
    lines = []
    for row in types:
        line = f"- {row.name}: {row.when_to_use or 'no guidance given.'}"

        if row.questions:
            line += f" Ask: {' '.join(row.questions)}"

        lines.append(line)

    return "\n".join(lines)


async def raise_from_call(*, session, payload: dict) -> dict:
    """Raise a ticket for the caller and tell the agent what to say.

    A missing type or subject returns words for the agent, not an error, so it can
    ask the caller. A new ticket is waited for briefly, in case the help desk gives
    a reference in time.
    """

    if session.interaction.is_simulation:
        return SIMULATED

    wanted = str(payload.get("ticket_type") or "").strip().casefold()
    types = await ticket_types(session.organisation_id)
    chosen = next((row for row in types if row.name.casefold() == wanted), None)
    if chosen is None:
        names = ", ".join(row.name for row in types)
        return {"status": "not_raised", "message": f"Choose one of: {names}."}

    if not str(payload.get("subject") or "").strip():
        return {"status": "not_raised", "message": "Give the ticket a subject."}

    answers = payload.get("answers")
    raised = await raise_ticket(
        NewTicket(
            organisation_id=session.organisation_id,
            interaction_id=session.interaction_id,
            ticket_type_id=chosen.pk,
            subject=str(payload["subject"]),
            description=str(payload.get("description") or "")[:5000],
            answers=[row for row in answers if isinstance(row, dict)]
            if isinstance(answers, list)
            else [],
            contact={"name": str(payload.get("caller_name") or "")},
        )
    )
    if raised.is_new:
        await _wait_until_sent(raised.ticket.pk)

    already = "" if raised.is_new else "This call already has this ticket. "
    return {
        "status": "raised" if raised.is_new else "already_raised",
        "reference": raised.ticket.reference,
        "message": (
            f"{already}Read the reference out one digit at a time and offer to "
            "repeat it. Tell them the team will follow up. Do not promise a time "
            "unless your instructions give one."
        ),
    }


async def _wait_until_sent(ticket_id) -> None:
    """The ticket is safe either way, so this only gives a fast desk a moment."""

    deadline = time.monotonic() + _WAIT_SECONDS
    while time.monotonic() < deadline:
        waiting = await SupportCase.objects.filter(
            pk=ticket_id, delivery_status=SupportCase.Delivery.SENDING
        ).aexists()
        if not waiting:
            return

        await asyncio.sleep(_POLL_SECONDS)

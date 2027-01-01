"""Raise a ticket: save it in Kora first, then send it.

The reference people hear is Kora's own, so it exists even when the help desk
is down.
"""

import logging
import secrets
from dataclasses import dataclass, field
from datetime import timedelta

from asgiref.sync import sync_to_async
from django.utils import timezone

from apps.common.db import atomic_core
from apps.common.exceptions import NotFoundError, ValidationError
from apps.customers.models import Customer, CustomerIdentifier
from apps.integrations.models import SupportCase
from apps.interactions.models import Interaction
from apps.organisations.models import Organisation
from apps.tickets.models import HelpDeskConnection, TicketType
from apps.tickets.services.privacy import remove_secrets

logger = logging.getLogger(__name__)

# The AI can't fill a help desk from one conversation. People can always add more.
MAX_BY_AI = 3
# The same person saving the same ticket twice: a double click, not a new ticket.
_DOUBLE_CLICK = timedelta(seconds=60)


@dataclass(frozen=True)
class NewTicket:
    organisation_id: object
    subject: str
    description: str
    ticket_type_id: object = None
    answers: list[dict] = field(default_factory=list)
    contact: dict = field(default_factory=dict)
    interaction_id: object = None
    customer_id: object = None
    raised_by_id: object = None

    @property
    def by_ai(self) -> bool:
        return self.raised_by_id is None


@dataclass(frozen=True)
class Raised:
    ticket: SupportCase
    is_new: bool


async def raise_ticket(new: NewTicket) -> Raised:
    raised = await _save(new)
    if raised.is_new:
        await start_sending(raised.ticket)

    return raised


async def start_sending(ticket: SupportCase) -> None:
    from workers.ticket_tasks import send_ticket

    if ticket.delivery_status != SupportCase.Delivery.SENDING:
        return

    try:
        await sync_to_async(send_ticket.delay)(str(ticket.pk))
    except Exception:  # noqa: BLE001 - the ticket is saved; the sweep sends it
        logger.exception("could not queue ticket=%s", ticket.pk)


@atomic_core
def _save(new: NewTicket) -> Raised:
    """Save a ticket, or return the one already raised for the same thing.

    The organisation row is locked, so ticket numbers have no repeats and two
    requests at once cannot both create one. Secrets are removed from the subject.
    Practice conversations are not sent to the help desk.
    """

    # One ticket at a time per organisation, so repeats and references are safe.
    Organisation.objects.select_for_update().get(pk=new.organisation_id)
    ticket_type = _ticket_type(new)
    interaction = _interaction(new)
    customer = _customer(new, interaction)
    subject = " ".join(remove_secrets(new.subject).split())[:200]
    if not subject:
        raise ValidationError("Give the ticket a subject.")

    earlier = _earlier_ticket(new, ticket_type, interaction, customer, subject)
    if earlier is not None:
        return Raised(ticket=earlier, is_new=False)

    connection = HelpDeskConnection.objects.filter(
        organisation_id=new.organisation_id
    ).first()
    will_send = (
        connection is not None
        and connection.status != HelpDeskConnection.Status.DRAFT
        and not (interaction is not None and interaction.is_simulation)
    )

    ticket = SupportCase.objects.create(
        organisation_id=new.organisation_id,
        customer=customer,
        interaction=interaction,
        ticket_type=ticket_type,
        reference=_new_reference(new.organisation_id),
        subject=subject,
        description=remove_secrets(new.description).strip(),
        answers=_answers(new.answers),
        contact=_contact(new.contact, interaction, customer),
        raised_by_id=new.raised_by_id,
        created_via=(
            SupportCase.CreatedVia.VOICE if new.by_ai else SupportCase.CreatedVia.MANUAL
        ),
        provider=connection.provider if connection and will_send else "",
        delivery_status=(
            SupportCase.Delivery.SENDING if will_send else SupportCase.Delivery.KEPT
        ),
    )

    return Raised(ticket=ticket, is_new=True)


def _ticket_type(new: NewTicket) -> TicketType | None:
    if not new.ticket_type_id:
        return None

    row = TicketType.objects.filter(
        organisation_id=new.organisation_id, pk=new.ticket_type_id
    ).first()
    if row is None:
        raise NotFoundError("Ticket type not found.")

    return row


def _interaction(new: NewTicket) -> Interaction | None:
    if not new.interaction_id:
        return None

    row = Interaction.objects.filter(
        organisation_id=new.organisation_id, pk=new.interaction_id
    ).first()
    if row is None:
        raise NotFoundError("Conversation not found.")

    return row


def _customer(new: NewTicket, interaction: Interaction | None) -> Customer | None:
    customer_id = new.customer_id or (interaction and interaction.customer_id)
    if not customer_id:
        return None

    row = Customer.objects.filter(
        organisation_id=new.organisation_id, pk=customer_id
    ).first()
    if row is None:
        raise NotFoundError("Customer not found.")

    return row


def _earlier_ticket(new, ticket_type, interaction, customer, subject):
    tickets = SupportCase.objects.filter(organisation_id=new.organisation_id)

    if not new.by_ai:
        return tickets.filter(
            raised_by_id=new.raised_by_id,
            interaction=interaction,
            customer=customer,
            ticket_type=ticket_type,
            subject=subject,
            created_at__gte=timezone.now() - _DOUBLE_CLICK,
        ).first()

    if interaction is None:
        return None

    by_ai = tickets.filter(interaction=interaction, raised_by__isnull=True)
    same = by_ai.filter(ticket_type=ticket_type).first()
    if same is None and by_ai.count() >= MAX_BY_AI:
        raise ValidationError("This conversation already has enough tickets.")

    return same


def _new_reference(organisation_id) -> str:
    """Digits only, so a caller can write it down and read it back."""

    for length in (6, 6, 6, 6, 8, 10):
        first = str(secrets.randbelow(9) + 1)
        rest = "".join(str(secrets.randbelow(10)) for _ in range(length - 1))
        reference = first + rest
        if not SupportCase.objects.filter(
            organisation_id=organisation_id, reference=reference
        ).exists():
            return reference

    raise ValidationError("Couldn't create a reference. Try again.")


def _answers(rows: list[dict]) -> list[dict]:
    cleaned = []
    for row in rows[:20]:
        question = str(row.get("question") or "").strip()[:200]
        answer = remove_secrets(str(row.get("answer") or "")).strip()[:2000]
        if question and answer:
            cleaned.append({"question": question, "answer": answer})

    return cleaned


def _contact(given: dict, interaction, customer) -> dict:
    """What the person typed wins, then the customer record, then the call."""

    known = known_contact(interaction, customer)
    return {
        key: str(given.get(key) or known.get(key) or "").strip()[:255]
        for key in ("name", "phone", "email")
    }


def known_contact(interaction, customer) -> dict:
    phone = ""

    if interaction is not None:
        outbound = interaction.direction == Interaction.Direction.OUTBOUND
        phone = interaction.to_number if outbound else interaction.from_number

    if not phone and customer is not None:
        identifier = CustomerIdentifier.objects.filter(
            customer=customer, identifier_type=CustomerIdentifier.Type.PHONE
        ).first()
        phone = identifier.normalized_value if identifier else ""

    return {"name": customer.display_name if customer else "", "phone": phone}

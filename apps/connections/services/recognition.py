"""Whose phone number is this?

Looks at Kora's customers and the CRM address book together. A match only says
whose number it is. It is never proof of who is on the line, and Kora never
guesses between two people.
"""

import re
from dataclasses import dataclass, field

from django.db import IntegrityError, transaction

from apps.common.db import atomic_core
from apps.connections.models import CrmPerson
from apps.customers.models import Customer, CustomerIdentifier
from apps.interactions.models import Interaction


@dataclass(frozen=True)
class Match:
    """Who has this number. ``several`` means nobody can be assumed."""

    customer: Customer | None = None
    people: list[CrmPerson] = field(default_factory=list)
    several: bool = False

    @property
    def person(self) -> CrmPerson | None:
        return self.people[0] if len(self.people) == 1 else None


def customer_number(interaction: Interaction) -> str:
    """The customer's side of the conversation, or "" when there is no number."""

    outbound = interaction.direction == Interaction.Direction.OUTBOUND
    number = interaction.to_number if outbound else interaction.from_number
    number = number or ""
    # Some phone providers leave out the "+".
    if re.fullmatch(r"[1-9]\d{9,14}", number):
        number = f"+{number}"

    return number if re.fullmatch(r"\+\d{8,15}", number) else ""


def find_now(organisation_id, number: str) -> Match:
    """Look, and change nothing."""

    if not number:
        return Match()

    identifier = (
        CustomerIdentifier.objects.filter(
            organisation_id=organisation_id,
            identifier_type=CustomerIdentifier.Type.PHONE,
            normalized_value=number,
        )
        .select_related("customer")
        .first()
    )

    customer = identifier.customer if identifier else None

    people = list(
        CrmPerson.objects.filter(
            organisation_id=organisation_id,
            phones__contains=[number],
        )
        .select_related("customer")
        .order_by("outside_id")[:10]
    )

    if len({person.name.casefold() for person in people}) == 1 and people[0].name:
        # The same name and number twice is one person saved twice, such as a
        # lead who became a contact.
        people = sorted(people, key=lambda person: person.customer_id is None)[:1]

    known = {person.customer_id for person in people if person.customer_id}

    if customer is not None:
        known.add(customer.pk)

    several = len(people) > 1 or len(known) > 1

    if customer is None and len(people) == 1:
        customer = people[0].customer

    return Match(customer=None if several else customer, people=people, several=several)


def recognise_now(organisation_id, number: str) -> Match:
    """Find who it is. Someone new from the CRM becomes a customer.

    Call it inside a transaction.
    """

    match = find_now(organisation_id, number)
    person = match.person
    if match.several or person is None or person.customer_id:
        return match

    customer = match.customer or _new_customer(person, number)
    if customer is None:
        # Another call from this number got there first.
        return find_now(organisation_id, number)

    CrmPerson.objects.filter(pk=person.pk).update(customer=customer)
    # The stubs type a nullable foreign key as always empty.
    person.customer = customer  # pyright: ignore[reportAttributeAccessIssue]

    return Match(customer=customer, people=[person])


def _new_customer(person: CrmPerson, number: str) -> Customer | None:
    try:
        with transaction.atomic():
            customer = Customer.objects.create(
                organisation_id=person.organisation_id,
                display_name=person.name,
                email=person.email,
            )
            CustomerIdentifier.objects.create(
                organisation_id=person.organisation_id,
                customer=customer,
                identifier_type=CustomerIdentifier.Type.PHONE,
                normalized_value=number,
            )
    except IntegrityError:
        return None

    return customer


find = atomic_core(find_now)
recognise = atomic_core(recognise_now)

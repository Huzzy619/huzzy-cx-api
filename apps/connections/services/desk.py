"""Who the desk shows while a person handles a conversation."""

from apps.connections.models import CrmPerson
from apps.connections.services.recognition import customer_number, find
from apps.customers.models import Customer
from apps.interactions.models import Interaction


async def who_is_this(interaction: Interaction) -> dict | None:
    """The customer, or whoever their number belongs to (``sure`` is then False)."""

    if interaction.customer_id:
        customer = await Customer.objects.filter(pk=interaction.customer_id).afirst()
        person = await _crm_person(customer) if customer else None
        return _shown(customer, person, sure=True)

    match = await find(interaction.organisation_id, customer_number(interaction))
    if match.several:
        return None

    person = match.person
    if person is not None:
        person = await _with_crm(person.pk)
    elif match.customer is not None:
        person = await _crm_person(match.customer)

    return _shown(match.customer, person, sure=False)


async def _crm_person(customer: Customer) -> CrmPerson | None:
    return await (
        CrmPerson.objects.filter(customer=customer)
        .select_related("connection")
        .afirst()
    )


async def _with_crm(person_id) -> CrmPerson | None:
    return await (
        CrmPerson.objects.filter(pk=person_id).select_related("connection").afirst()
    )


def _shown(
    customer: Customer | None, person: CrmPerson | None, *, sure: bool
) -> dict | None:
    """Who this seems to be, for the agent's screen. ``sure`` is false for a guess."""

    name = (customer.display_name if customer else "") or (
        person.name if person else ""
    )
    if not name and person is None:
        return None

    return {
        "name": name,
        "sure": sure,
        "customer_id": str(customer.pk) if customer else None,
        "crm": person.connection.get_provider_display() if person else "",
        "owner_name": person.owner_name if person else "",
        "url": person.url if person else "",
    }

"""What the Raise a ticket form starts with. The person edits it before saving."""

from asgiref.sync import sync_to_async

from apps.common.exceptions import NotFoundError
from apps.customers.models import Customer
from apps.interactions.repositories import (
    interaction_repository,
    interaction_summary_repository,
)
from apps.tickets.services.privacy import remove_secrets
from apps.tickets.services.raising import known_contact


async def draft_ticket(*, organisation_id, interaction_id=None, customer_id=None):
    interaction = customer = None
    description = ""

    if interaction_id:
        interaction = await interaction_repository.in_organisation(
            organisation_id=organisation_id, interaction_id=interaction_id
        )
        if interaction is None:
            raise NotFoundError("Conversation not found.")

        customer = interaction.customer
        texts = await interaction_summary_repository.latest_texts(interaction_id)
        description = next((text for text in texts or () if text), "")
    elif customer_id:
        customer = await Customer.objects.filter(
            organisation_id=organisation_id, pk=customer_id
        ).afirst()
        if customer is None:
            raise NotFoundError("Customer not found.")

    contact = await sync_to_async(known_contact)(interaction, customer)
    return {
        "description": remove_secrets(description),
        "contact": {"email": "", **contact},
    }

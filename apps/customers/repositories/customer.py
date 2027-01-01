"""Database access for customers and the identifiers that find them."""

from django.db.models import Q

from apps.common.base_repository import BaseRepository
from apps.common.phone import normalise_phone
from apps.customers.models import Customer, CustomerIdentifier


class CustomerRepository(BaseRepository[Customer]):
    model = Customer

    async def for_organisation(self, organisation_id, q: str | None = None):
        qs = self.filter(organisation_id=organisation_id)
        q = (q or "").strip()
        if q:
            # Name, the CRM reference, or any identifier (a phone in any format).
            match = (
                Q(display_name__icontains=q)
                | Q(external_reference__iexact=q)
                | Q(identifiers__normalized_value__iexact=q)
            )

            phone = normalise_phone(q)
            if phone:
                match |= Q(identifiers__normalized_value=phone)

            qs = qs.filter(match).distinct()

        # A queryset, not a sliced list: the page envelope counts and pages it.
        # Slicing here capped `count` at 100.
        return qs.order_by("-created_at", "-id")

    async def in_organisation(self, *, organisation_id, customer_id) -> Customer | None:
        return await self.afilter_first(organisation_id=organisation_id, id=customer_id)


class CustomerIdentifierRepository(BaseRepository[CustomerIdentifier]):
    model = CustomerIdentifier


customer_repository = CustomerRepository()
customer_identifier_repository = CustomerIdentifierRepository()

from __future__ import annotations

from apps.common.base_repository import BaseRepository
from apps.customers.models import Customer, CustomerIdentifier


class CustomerRepository(BaseRepository[Customer]):
    model = Customer

    def for_organisation(self, organisation_id, q: str | None = None) -> list[Customer]:
        qs = self.filter(organisation_id=organisation_id)
        if q:
            qs = qs.filter(display_name__icontains=q)
        return list(qs.order_by("-created_at")[:100])

    def in_organisation(self, *, organisation_id, customer_id) -> Customer | None:
        return self.filter_first(organisation_id=organisation_id, id=customer_id)


class CustomerIdentifierRepository(BaseRepository[CustomerIdentifier]):
    model = CustomerIdentifier


customer_repository = CustomerRepository()
customer_identifier_repository = CustomerIdentifierRepository()

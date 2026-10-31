from __future__ import annotations

from apps.common.base_repository import BaseRepository
from apps.customers.models import Customer, CustomerIdentifier


class CustomerRepository(BaseRepository[Customer]):
    model = Customer


class CustomerIdentifierRepository(BaseRepository[CustomerIdentifier]):
    model = CustomerIdentifier


customer_repository = CustomerRepository()
customer_identifier_repository = CustomerIdentifierRepository()

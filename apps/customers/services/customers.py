"""Customer reads and creation."""

from typing import Any
from uuid import UUID

from django.core.exceptions import ObjectDoesNotExist
from django.db import IntegrityError
from django.http import Http404

from apps.common.base_service import BaseService
from apps.common.db import atomic_core
from apps.common.exceptions import ValidationError
from apps.common.phone import require_phone
from apps.customers.models import Customer, CustomerIdentifier
from apps.customers.repositories import (
    customer_identifier_repository,
    customer_repository,
)
from apps.organisations.repositories import organisation_repository


@atomic_core
def _create_customer(
    *,
    organisation,
    display_name: str = "",
    external_reference: str = "",
    phone: str = "",
) -> Customer:
    customer = customer_repository.create(
        organisation=organisation,
        display_name=display_name,
        external_reference=external_reference,
    )
    if phone.strip():
        normalised = require_phone(
            phone, "Enter a valid phone number, including country code."
        )
        try:
            customer_identifier_repository.create(
                organisation=organisation,
                customer=customer,
                identifier_type=CustomerIdentifier.Type.PHONE,
                normalized_value=normalised,
            )
        except IntegrityError as exc:
            raise ValidationError(
                "That phone number is already linked to a customer."
            ) from exc
    return customer


class ListCustomersService(BaseService):
    def __init__(self, *, organisation_id, q: str | None):
        self.organisation_id = organisation_id
        self.q = q

    async def process(self, *args: Any, **kwargs: Any) -> list[Customer]:
        return await customer_repository.for_organisation(self.organisation_id, self.q)


class GetCustomerService(BaseService):
    def __init__(self, *, organisation_id, customer_id: UUID):
        self.organisation_id = organisation_id
        self.customer_id = customer_id

    async def process(self, *args: Any, **kwargs: Any) -> Customer:
        customer = await customer_repository.in_organisation(
            organisation_id=self.organisation_id,
            customer_id=self.customer_id,
        )
        if customer is None:
            raise Http404
        return customer


class CreateCustomerService(BaseService):
    def __init__(self, *, organisation_id, **fields: Any):
        self.organisation_id = organisation_id
        self.fields = fields

    async def process(self, *args: Any, **kwargs: Any) -> Customer:
        try:
            organisation = await organisation_repository.aget(pk=self.organisation_id)
        except ObjectDoesNotExist as exc:
            raise Http404 from exc
        return await _create_customer(organisation=organisation, **self.fields)

"""Customer reads and creation."""

from typing import Any
from uuid import UUID

from django.core.exceptions import ObjectDoesNotExist
from django.db import IntegrityError
from django.http import Http404

from apps.audit.models import arecord_audit_event, record_audit_event
from apps.common.base_service import BaseService
from apps.common.db import atomic_core
from apps.common.exceptions import NotFoundError, ValidationError
from apps.common.pagination import PagedRows
from apps.common.phone import require_phone
from apps.customers.models import Customer, CustomerIdentifier
from apps.customers.repositories import (
    customer_identifier_repository,
    customer_repository,
)
from apps.identity.services.factors.otp import mask_email, mask_phone
from apps.interactions.repositories import interaction_repository
from apps.organisations.repositories import organisation_repository


@atomic_core
def _create_customer(
    *,
    organisation,
    display_name: str = "",
    external_reference: str = "",
    email: str = "",
    phone: str = "",
) -> Customer:
    customer = customer_repository.create(
        organisation=organisation,
        display_name=display_name,
        external_reference=external_reference,
        email=email,
    )

    _add_phone(customer, phone)
    return customer


def _add_phone(customer: Customer, phone: str) -> None:
    if not phone.strip():
        return

    normalised = require_phone(
        phone, "Enter a valid phone number, including country code."
    )
    owner = customer_identifier_repository.filter(
        organisation_id=customer.organisation_id,
        identifier_type=CustomerIdentifier.Type.PHONE,
        normalized_value=normalised,
    ).first()
    if owner is not None and owner.customer_id == customer.pk:
        return

    try:
        customer_identifier_repository.create(
            organisation_id=customer.organisation_id,
            customer=customer,
            identifier_type=CustomerIdentifier.Type.PHONE,
            normalized_value=normalised,
        )
    except IntegrityError as exc:
        raise ValidationError(
            "That phone number is already linked to a customer."
        ) from exc


@atomic_core
def update_customer(
    *, organisation_id, customer_id, user_id, changes: dict[str, Any]
) -> Customer:
    customer = (
        customer_repository.filter(organisation_id=organisation_id, id=customer_id)
        .select_for_update()
        .first()
    )
    if customer is None:
        raise NotFoundError("Customer not found.")

    phone = changes.pop("phone", "")

    for name, value in changes.items():
        setattr(customer, name, value.strip())

    customer.save()
    _add_phone(customer, phone)

    record_audit_event(
        organisation=customer.organisation,
        actor_type="user",
        actor_id=str(user_id),
        action="customer.updated",
        resource_type="Customer",
        resource_id=str(customer.pk),
        # Which fields, never the values.
        metadata={"fields": sorted([*changes, *(["phone"] if phone else [])])},
    )

    return customer


class ListCustomersService(BaseService):
    def __init__(self, *, organisation_id, q: str | None):
        self.organisation_id = organisation_id
        self.q = q

    async def process(self, *args: Any, **kwargs: Any) -> PagedRows:
        customers = await customer_repository.for_organisation(
            self.organisation_id, self.q
        )
        return PagedRows(customers, build=_with_contact)


async def _with_contact(customers: list[Customer]) -> list[dict]:
    contact = await interaction_repository.contact_by_customer(
        [customer.id for customer in customers]
    )
    return [
        {
            "id": customer.id,
            "display_name": customer.display_name,
            "external_reference": customer.external_reference,
            "email": mask_email(customer.email),
            "conversation_count": count,
            "last_contact_at": last,
        }
        for customer in customers
        for count, last in [contact.get(customer.id, (0, None))]
    ]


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


def mask_identifier(identifier_type: str, value: str) -> str:
    """Phones keep the country prefix and last two digits; other ids their last four."""

    value = value or ""

    if identifier_type == CustomerIdentifier.Type.PHONE:
        return mask_phone(value)
    if len(value) <= 4:
        return "•" * len(value)

    return f"{'•' * min(len(value) - 4, 8)}{value[-4:]}"


def _identifier_out(row: CustomerIdentifier) -> dict[str, Any]:
    return {
        "id": row.id,
        "identifier_type": row.identifier_type,
        "masked": mask_identifier(row.identifier_type, row.normalized_value),
        "verified": row.verified_at is not None,
    }


async def customer_detail(
    *, organisation_id, customer_id: UUID, full_email: bool = False
) -> dict[str, Any]:
    """One customer. ``full_email`` is for people who may edit them."""

    customer = await GetCustomerService(
        organisation_id=organisation_id, customer_id=customer_id
    ).process()
    identifiers = [
        _identifier_out(row)
        async for row in CustomerIdentifier.objects.filter(
            organisation_id=organisation_id, customer_id=customer.id
        ).order_by("identifier_type", "created_at")
    ]
    return {
        "id": customer.id,
        "display_name": customer.display_name,
        "external_reference": customer.external_reference,
        "email": customer.email if full_email else mask_email(customer.email),
        "crm": await _crm_person(customer),
        "created_at": customer.created_at,
        "identifiers": identifiers,
    }


async def _crm_person(customer: Customer) -> dict[str, Any] | None:
    from apps.connections.models import CrmPerson

    person = await (
        CrmPerson.objects.filter(customer=customer)
        .select_related("connection")
        .afirst()
    )
    if person is None:
        return None

    return {
        "crm": person.connection.get_provider_display(),
        "name": person.name,
        "owner_name": person.owner_name,
        "url": person.url,
    }


async def reveal_identifier(
    *, principal, customer_id: UUID, identifier_id: UUID, client: str
) -> dict[str, Any]:
    """The full value, once, with an audit row (who, which field, from which app)."""

    row = await CustomerIdentifier.objects.filter(
        organisation_id=principal.organisation_id,
        customer_id=customer_id,
        id=identifier_id,
    ).afirst()
    if row is None:
        raise Http404

    await arecord_audit_event(
        organisation=await organisation_repository.aget(pk=principal.organisation_id),
        actor_type="user",
        actor_id=str(principal.user_id),
        action="customer.identifier_revealed",
        resource_type="CustomerIdentifier",
        resource_id=str(row.id),
        metadata={
            "customer_id": str(customer_id),
            "identifier_type": row.identifier_type,
            "client": client,
        },
    )

    return {
        "id": row.id,
        "identifier_type": row.identifier_type,
        "value": row.normalized_value,
    }

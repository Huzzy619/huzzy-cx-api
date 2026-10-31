"""Customer persistence used by the control-plane API."""

from __future__ import annotations

from django.db import IntegrityError, transaction

from apps.common.exceptions import ValidationError
from apps.customers.models import Customer, CustomerIdentifier


def normalise_phone(value: str) -> str:
    clean = "".join(ch for ch in (value or "") if ch.isdigit() or ch == "+")
    if clean and not clean.startswith("+"):
        clean = f"+{clean}"
    return clean


@transaction.atomic
def create_customer(
    *,
    organisation,
    display_name: str = "",
    external_reference: str = "",
    phone: str = "",
) -> Customer:
    customer = Customer.objects.create(
        organisation=organisation,
        display_name=display_name,
        external_reference=external_reference,
    )
    normalised = normalise_phone(phone)
    if normalised:
        try:
            CustomerIdentifier.objects.create(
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

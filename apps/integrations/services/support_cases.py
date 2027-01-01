"""Support cases for the desk: list, read, open and update.

Voice agents only look cases up (``get_support_case`` needs a verified
caller); people open and update them here.
"""

import secrets

from django.db import IntegrityError

from apps.common.db import atomic_core
from apps.common.exceptions import NotFoundError, ValidationError
from apps.customers.models import Customer
from apps.integrations.models import SupportCase


def new_reference() -> str:
    return f"CASE-{secrets.token_hex(3).upper()}"


def cases_for(*, organisation_id, status: str = "", customer_id=None):
    qs = SupportCase.objects.filter(organisation_id=organisation_id)

    if status:
        qs = qs.filter(status=status)
    if customer_id:
        qs = qs.filter(customer_id=customer_id)

    return qs.order_by("-created_at", "-id")


async def get_case(*, organisation_id, case_id) -> SupportCase:
    row = await SupportCase.objects.filter(
        organisation_id=organisation_id, pk=case_id
    ).afirst()
    if row is None:
        raise NotFoundError("Support case not found.")

    return row


@atomic_core
def open_case(
    *,
    organisation_id,
    subject: str,
    customer_id=None,
    reference: str = "",
    external_reference: str = "",
    created_via: str = SupportCase.CreatedVia.MANUAL,
) -> SupportCase:
    if (
        customer_id
        and not Customer.objects.filter(
            organisation_id=organisation_id, pk=customer_id
        ).exists()
    ):
        raise ValidationError("Customer not found in this organisation.")

    try:
        return SupportCase.objects.create(
            organisation_id=organisation_id,
            customer_id=customer_id,
            reference=(reference or "").strip() or new_reference(),
            subject=subject.strip(),
            external_reference=external_reference.strip(),
            created_via=created_via,
        )
    except IntegrityError as exc:
        raise ValidationError("A case with this reference already exists.") from exc


@atomic_core
def update_case(*, organisation_id, case_id, data: dict) -> SupportCase:
    row = (
        SupportCase.objects.select_for_update()
        .filter(organisation_id=organisation_id, pk=case_id)
        .first()
    )
    if row is None:
        raise NotFoundError("Support case not found.")

    for name in ("subject", "status", "external_reference"):
        if data.get(name) is not None:
            setattr(row, name, str(data[name]).strip())

    row.save()
    return row

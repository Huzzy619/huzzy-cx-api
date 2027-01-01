"""Who a direct call goes to, and whether they may be called.

A customer's numbers are masked in the console, so the browser names a number by
its id and the full number never leaves the server.
"""

from dataclasses import dataclass, field
from uuid import UUID

from apps.campaigns.repositories.campaign import campaign_contact_repository
from apps.campaigns.services.dialling.eligibility import (
    blocked_numbers,
    is_dialable_phone,
)
from apps.common.exceptions import (
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)
from apps.common.permissions import Permission
from apps.customers.models import CustomerIdentifier
from apps.customers.repositories.customer import (
    customer_identifier_repository,
    customer_repository,
)
from apps.identity.services.factors.otp import mask_phone

BLOCKED = "This person has opted out of calls or is on your do-not-call list."


@dataclass(frozen=True)
class PhoneChoice:
    id: UUID
    number: str
    label: str
    blocked: bool


@dataclass(frozen=True)
class CallTarget:
    name: str
    customer_id: UUID | None
    phones: list[PhoneChoice]
    # Kept on the call, so a contact's call can be traced to their campaign.
    source: dict[str, str] = field(default_factory=dict)

    def choose(self, phone_id: UUID | None) -> PhoneChoice:
        phone = next(
            (row for row in self.phones if phone_id is None or row.id == phone_id),
            None,
        )
        if phone is None:
            raise ValidationError("There is no phone number to call for this person.")
        if phone.blocked:
            raise ValidationError(BLOCKED)
        if not is_dialable_phone(phone.number):
            raise ValidationError("This phone number can’t be called.")

        return phone


async def find_target(
    *,
    organisation_id,
    permissions,
    customer_id: UUID | None = None,
    contact_id: UUID | None = None,
) -> CallTarget:
    """Anyone who can see the person can call them."""

    if (customer_id is None) == (contact_id is None):
        raise ValidationError("Choose one customer or one contact to call.")

    if customer_id is not None:
        _require(permissions, Permission.INTERACTIONS_READ)
        return await _customer_target(organisation_id, customer_id)

    _require(permissions, Permission.CAMPAIGNS_READ)
    return await _contact_target(organisation_id, contact_id)


def _require(permissions, permission: str) -> None:
    if permission not in permissions:
        raise PermissionDeniedError("You don’t have access to this person.")


async def _customer_target(organisation_id, customer_id) -> CallTarget:
    customer = await customer_repository.in_organisation(
        organisation_id=organisation_id, customer_id=customer_id
    )
    if customer is None:
        raise NotFoundError("Customer not found.")

    rows = [
        row
        async for row in customer_identifier_repository.filter(
            organisation_id=organisation_id,
            customer_id=customer.id,
            identifier_type=CustomerIdentifier.Type.PHONE,
        ).order_by("created_at")
    ]

    blocked = await _blocked(organisation_id, {row.normalized_value for row in rows})

    return CallTarget(
        name=customer.display_name or "Unnamed customer",
        customer_id=customer.id,
        phones=[
            PhoneChoice(
                id=row.id,
                number=row.normalized_value,
                label=mask_phone(row.normalized_value),
                blocked=row.normalized_value in blocked,
            )
            for row in rows
        ],
    )


async def _contact_target(organisation_id, contact_id) -> CallTarget:
    contact = await campaign_contact_repository.afilter_first(
        organisation_id=organisation_id, id=contact_id
    )
    if contact is None:
        raise NotFoundError("Contact not found.")

    number = contact.phone_number
    known = await customer_identifier_repository.afilter_first(
        organisation_id=organisation_id,
        identifier_type=CustomerIdentifier.Type.PHONE,
        normalized_value=number,
        related_objects=["customer"],
    )

    name = (contact.attributes or {}).get("name") or (
        known.customer.display_name if known else ""
    )
    blocked = await _blocked(organisation_id, {number})

    return CallTarget(
        name=name or number,
        customer_id=known.customer_id if known else None,
        phones=[
            PhoneChoice(
                id=contact.id,
                number=number,
                # The campaign page already shows contacts' numbers in full.
                label=number,
                blocked=number in blocked,
            )
        ],
        source={
            "campaign_id": str(contact.campaign_id),
            "campaign_contact_id": str(contact.id),
        },
    )


async def _blocked(organisation_id, numbers: set[str]) -> set[str]:
    from asgiref.sync import sync_to_async

    return await sync_to_async(blocked_numbers)(organisation_id, numbers)

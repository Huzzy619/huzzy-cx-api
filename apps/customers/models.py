"""Customer and customer identifier models.

A phone number is an identifier, not proof of identity. For fintech customers
transaction data stays in the customer's own payment system; Kora CX stores
only the references and context needed to support the caller.
"""

from typing import TYPE_CHECKING
from uuid import UUID

from django.contrib.postgres.indexes import GinIndex, OpClass
from django.db import models
from django.db.models.functions import Upper

from apps.common.models import BaseModel
from apps.organisations.models import Organisation


class Customer(BaseModel):
    if TYPE_CHECKING:
        organisation_id: UUID

    organisation = models.ForeignKey(
        Organisation,
        on_delete=models.PROTECT,
        related_name="customers",
    )
    display_name = models.CharField(max_length=200, blank=True)
    # The business's own number for this customer.
    external_reference = models.CharField(max_length=200, blank=True)
    email = models.EmailField(blank=True, default="")
    metadata = models.JSONField(default=dict, blank=True)

    class Meta(BaseModel.Meta):
        indexes = [
            models.Index(
                fields=["organisation", "external_reference"],
                name="customer_external_ref_idx",
            ),
            # Searching for part of a name or reference (``__icontains``).
            GinIndex(
                OpClass(Upper("display_name"), name="gin_trgm_ops"),
                name="customer_name_search_idx",
            ),
            GinIndex(
                OpClass(Upper("external_reference"), name="gin_trgm_ops"),
                name="customer_ref_search_idx",
            ),
        ]

    def __str__(self) -> str:
        return self.display_name or str(self.id)


class CustomerIdentifier(BaseModel):
    class Type(models.TextChoices):
        PHONE = "phone", "Phone"
        CRM_ID = "crm_id", "CRM ID"

    if TYPE_CHECKING:
        customer_id: UUID

    organisation = models.ForeignKey(
        Organisation,
        on_delete=models.PROTECT,
        related_name="customer_identifiers",
    )
    customer = models.ForeignKey(
        Customer,
        on_delete=models.CASCADE,
        related_name="identifiers",
    )
    identifier_type = models.CharField(max_length=20, choices=Type.choices)
    normalized_value = models.CharField(max_length=255)
    verified_at = models.DateTimeField(null=True, blank=True)

    class Meta(BaseModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=[
                    "organisation",
                    "identifier_type",
                    "normalized_value",
                ],
                name="uniq_customer_identifier_per_org",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.identifier_type}:{self.normalized_value}"


class IdentityCheck(BaseModel):
    """How a business wants its customers' identity checked. No row: it isn't."""

    class Method(models.TextChoices):
        # Agents never ask, and private details stay with the team.
        OFF = "off", "Don't check"
        # A number that belongs to one customer is enough.
        PHONE = "phone", "Go by their phone number"
        CODE = "code", "Text them a code"
        REFERENCE = "reference", "Ask for their customer number"

    if TYPE_CHECKING:

        def get_method_display(self) -> str: ...

    # The methods where the agent has something to ask for.
    ASKS = frozenset({Method.CODE, Method.REFERENCE})

    organisation = models.OneToOneField(
        Organisation,
        on_delete=models.CASCADE,
        related_name="identity_check",
    )
    method = models.CharField(max_length=20, choices=Method.choices, default=Method.OFF)

    def __str__(self) -> str:
        return self.get_method_display()

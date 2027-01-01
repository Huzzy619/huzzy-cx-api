"""The CRM a business already uses.

The CRM stays the home of its people. Kora keeps a light address book (name,
phone, email, owner and a link) to recognise who is calling, and adds each
finished conversation to that person's page.
"""

from typing import TYPE_CHECKING
from uuid import UUID

from django.contrib.postgres.fields import ArrayField
from django.contrib.postgres.indexes import GinIndex
from django.db import models

from apps.common.models import BaseModel

if TYPE_CHECKING:
    from django.db.models.manager import RelatedManager


class CrmConnection(BaseModel):
    """The one CRM an organisation is signed in to."""

    if TYPE_CHECKING:
        organisation_id: UUID
        connected_by_id: UUID | None
        people: RelatedManager[CrmPerson]
        records: RelatedManager[CrmRecord]

        def get_provider_display(self) -> str: ...

    class Provider(models.TextChoices):
        HUBSPOT = "hubspot", "HubSpot"
        ZOHO = "zoho", "Zoho CRM"

    class Status(models.TextChoices):
        CONNECTED = "connected", "Connected"
        # The CRM refused the sign-in. Records wait until someone signs in again.
        ERROR = "error", "Needs attention"

    organisation = models.OneToOneField(
        "organisations.Organisation",
        on_delete=models.PROTECT,
        related_name="crm",
    )
    provider = models.CharField(max_length=20, choices=Provider.choices)
    account_id = models.CharField(max_length=64)
    account_name = models.CharField(max_length=255, blank=True)
    # Tokens and the addresses they work with.
    vault_secret_ref = models.CharField(max_length=255, blank=True)
    token_expires_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(
        max_length=16, choices=Status.choices, default=Status.CONNECTED
    )
    last_error = models.CharField(max_length=255, blank=True)
    connected_by = models.ForeignKey(
        "identity.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )

    # What the business switched on.
    log_conversations = models.BooleanField(default=True)
    add_new_people = models.BooleanField(default=False)
    # Conversations that ended before this are never added.
    log_from = models.DateTimeField()
    last_logged_at = models.DateTimeField(null=True, blank=True)

    # Reading people. ``read_to`` stays empty until the first full read is done.
    read_to = models.DateTimeField(null=True, blank=True)
    # The read under way: when it began, whether it covers everyone, its place.
    read_started_at = models.DateTimeField(null=True, blank=True)
    reading_everyone = models.BooleanField(default=True)
    read_cursor = models.TextField(blank=True, default="")
    # A full read also drops people who are no longer in the CRM.
    everyone_read_at = models.DateTimeField(null=True, blank=True)

    def __str__(self) -> str:
        return f"{self.get_provider_display()}: {self.account_name}"


class CrmPerson(BaseModel):
    """One entry in the address book.

    They become a Kora customer the first time they get in touch.
    """

    if TYPE_CHECKING:
        organisation_id: UUID
        customer_id: UUID | None

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.PROTECT,
        related_name="crm_people",
    )
    connection = models.ForeignKey(
        CrmConnection, on_delete=models.CASCADE, related_name="people"
    )
    # Which list they are in, then their ID there: "Leads:4876".
    outside_id = models.CharField(max_length=80)
    name = models.CharField(max_length=200, blank=True)
    email = models.CharField(max_length=254, blank=True)
    phones = ArrayField(models.CharField(max_length=20), default=list, blank=True)
    owner_name = models.CharField(max_length=200, blank=True)
    url = models.CharField(max_length=512, blank=True)
    customer = models.ForeignKey(
        "customers.Customer",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="crm_people",
    )

    class Meta(BaseModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["connection", "outside_id"], name="uniq_crm_person"
            ),
        ]
        indexes = [GinIndex(fields=["phones"], name="crm_person_phones_idx")]

    def __str__(self) -> str:
        return self.name or self.outside_id


class CrmRecord(BaseModel):
    """One conversation on its way to the CRM."""

    if TYPE_CHECKING:
        organisation_id: UUID
        interaction_id: UUID
        person_id: UUID | None
        connection_id: UUID

    class Status(models.TextChoices):
        SENDING = "sending", "Sending"
        SENT = "sent", "Added"
        # Nobody in the CRM has this number.
        NOBODY = "nobody", "Not in your CRM"
        # More than one person has it, so somebody has to choose.
        SEVERAL = "several", "Choose a person"
        FAILED = "failed", "Not added"
        # No clear answer. Look in the CRM before sending it again.
        CHECK = "check", "Check your CRM"

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.PROTECT,
        related_name="crm_records",
    )
    connection = models.ForeignKey(
        CrmConnection, on_delete=models.CASCADE, related_name="records"
    )
    interaction = models.ForeignKey(
        "interactions.Interaction",
        on_delete=models.CASCADE,
        related_name="crm_records",
    )
    person = models.ForeignKey(
        CrmPerson,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="records",
    )
    status = models.CharField(
        max_length=16, choices=Status.choices, default=Status.SENDING
    )
    error = models.CharField(max_length=255, blank=True)
    outside_id = models.CharField(max_length=80, blank=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    next_attempt_at = models.DateTimeField(null=True, blank=True)
    claimed_until = models.DateTimeField(null=True, blank=True)
    # An earlier attempt may have been saved, so look before sending again.
    maybe_sent = models.BooleanField(default=False)
    sent_at = models.DateTimeField(null=True, blank=True)

    class Meta(BaseModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["connection", "interaction"], name="uniq_crm_record"
            ),
        ]
        indexes = [
            models.Index(
                fields=["status", "next_attempt_at"], name="crm_record_due_idx"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.interaction_id}: {self.status}"

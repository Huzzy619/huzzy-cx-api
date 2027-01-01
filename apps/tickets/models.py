"""Where a business's tickets go, and the kinds of ticket it raises.

The ticket itself is ``apps.integrations.models.SupportCase``. The business's
own help desk stays the place where tickets are worked on.
"""

from typing import TYPE_CHECKING
from uuid import UUID

from django.db import models

from apps.common.models import BaseModel


class HelpDeskConnection(BaseModel):
    """The one place an organisation's tickets are sent."""

    if TYPE_CHECKING:
        organisation_id: UUID
        tool_id: UUID | None
        connected_by_id: UUID | None

        def get_provider_display(self) -> str: ...

    class Provider(models.TextChoices):
        FRESHDESK = "freshdesk", "Freshdesk"
        EMAIL = "email", "Email"
        OWN_SYSTEM = "own_system", "Your own system"

    class Status(models.TextChoices):
        # Saved, but no test ticket has arrived yet: nothing is sent.
        DRAFT = "draft", "Not tested yet"
        CONNECTED = "connected", "Connected"
        # The help desk refused the sign-in. Tickets wait until it is fixed.
        ERROR = "error", "Needs attention"

    organisation = models.OneToOneField(
        "organisations.Organisation",
        on_delete=models.PROTECT,
        related_name="help_desk",
    )
    provider = models.CharField(max_length=20, choices=Provider.choices)
    # Freshdesk: the account address. Email: where tickets are emailed.
    account = models.CharField(max_length=255, blank=True)
    vault_secret_ref = models.CharField(max_length=255, blank=True)
    # Your own system: the connected tool that creates a ticket, and what each
    # of its fields is filled with.
    tool = models.ForeignKey(
        "integrations.ToolDefinition",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="help_desks",
    )
    field_map = models.JSONField(default=dict, blank=True)
    status = models.CharField(
        max_length=16, choices=Status.choices, default=Status.DRAFT
    )
    last_error = models.CharField(max_length=255, blank=True)
    last_sent_at = models.DateTimeField(null=True, blank=True)
    # Ticket changes in the help desk have been read up to this time.
    followed_to = models.DateTimeField(null=True, blank=True)
    connected_by = models.ForeignKey(
        "identity.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )

    def __str__(self) -> str:
        return f"{self.get_provider_display()}: {self.account}"


class TicketType(BaseModel):
    """A kind of ticket: when to raise it, what to ask and where it goes."""

    if TYPE_CHECKING:
        organisation_id: UUID

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.PROTECT,
        related_name="ticket_types",
    )
    name = models.CharField(max_length=60)
    when_to_use = models.CharField(max_length=300, blank=True)
    # What the customer is asked, in order.
    questions = models.JSONField(default=list, blank=True)
    # The help desk's own type, group and priority.
    destination = models.JSONField(default=dict, blank=True)
    position = models.PositiveSmallIntegerField(default=0)

    class Meta(BaseModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["organisation", "name"],
                name="uniq_ticket_type_name_per_org",
            ),
        ]

    def __str__(self) -> str:
        return self.name

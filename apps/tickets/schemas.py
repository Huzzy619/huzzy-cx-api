"""Request and response shapes for tickets and the help desk setup."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from ninja import Field, Schema

ProviderName = Literal["freshdesk", "email", "own_system"]
DeliveryName = Literal["kept", "sending", "sent", "failed", "check"]


class HelpDeskIn(Schema):
    provider: ProviderName
    account: str = Field(default="", max_length=255)
    api_key: str = Field(default="", max_length=255)
    tool_id: UUID | None = None
    # {"their field": {"from": "subject"} or {"value": "fixed text"}}
    field_map: dict[str, dict[str, str]] = Field(default_factory=dict)


class HelpDeskOut(Schema):
    provider: str
    account: str
    status: str
    last_error: str
    last_sent_at: datetime | None
    tool_id: UUID | None
    field_map: dict


class HelpDeskState(Schema):
    """``help_desk`` is null until one is connected."""

    help_desk: HelpDeskOut | None


class OptionOut(Schema):
    value: int | str
    label: str


class HelpDeskOptionsOut(Schema):
    groups: list[OptionOut] = Field(default_factory=list)
    types: list[OptionOut] = Field(default_factory=list)
    priorities: list[OptionOut] = Field(default_factory=list)


class TicketToolField(Schema):
    name: str
    description: str
    required: bool


class TicketToolOut(Schema):
    id: UUID
    name: str
    source_name: str
    fields: list[TicketToolField]


class SentTestOut(Schema):
    help_desk: HelpDeskOut
    number: str
    url: str
    needs_code: bool


class CodeIn(Schema):
    code: str = Field(min_length=1, max_length=20)


class Destination(Schema):
    group: int | None = None
    type: str = Field(default="", max_length=100)
    priority: int | None = Field(default=None, ge=1, le=4)


class TicketTypeIn(Schema):
    name: str = Field(min_length=1, max_length=60)
    when_to_use: str = Field(default="", max_length=300)
    questions: list[str] = Field(default_factory=list, max_length=8)
    destination: Destination = Field(default_factory=Destination)


class TicketTypeOut(Schema):
    id: UUID
    name: str
    when_to_use: str
    questions: list[str]
    destination: dict


class Answer(Schema):
    question: str = Field(max_length=200)
    answer: str = Field(max_length=2000)


class Contact(Schema):
    name: str = Field(default="", max_length=200)
    phone: str = Field(default="", max_length=32)
    email: str = Field(default="", max_length=254)


class TicketIn(Schema):
    ticket_type_id: UUID
    subject: str = Field(min_length=1, max_length=200)
    description: str = Field(min_length=1, max_length=5000)
    answers: list[Answer] = Field(default_factory=list, max_length=20)
    contact: Contact = Field(default_factory=Contact)
    interaction_id: UUID | None = None
    customer_id: UUID | None = None


class ArrivedIn(Schema):
    number: str = Field(default="", max_length=255)


class TicketDraftOut(Schema):
    description: str
    contact: Contact


class TicketOut(Schema):
    id: UUID
    reference: str
    subject: str
    description: str
    answers: list[Answer]
    contact: dict
    ticket_type: str
    provider: str
    delivery_status: str
    delivery_error: str
    external_reference: str
    external_url: str
    status: str
    # The help desk's own word for the status. Blank when Kora can't see it.
    external_status: str
    external_updated_at: datetime | None
    interaction_id: UUID | None
    customer_id: UUID | None
    customer_name: str
    # Blank when the AI agent raised it.
    raised_by: str
    created_at: datetime

    @staticmethod
    def resolve_ticket_type(row) -> str:
        return row.ticket_type.name if row.ticket_type else ""

    @staticmethod
    def resolve_customer_name(row) -> str:
        name = row.customer.display_name if row.customer else ""
        return name or row.contact.get("name", "")

    @staticmethod
    def resolve_raised_by(row) -> str:
        return row.raised_by.full_name if row.raised_by else ""

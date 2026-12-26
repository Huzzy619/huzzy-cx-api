"""Customer API contracts."""

from datetime import datetime
from uuid import UUID

from ninja import Schema
from pydantic import Field


class CustomerCreate(Schema):
    display_name: str = Field(default="", max_length=200)
    external_reference: str = Field(default="", max_length=200)
    phone: str = Field(default="", max_length=32)


class CustomerRead(Schema):
    id: UUID
    display_name: str
    external_reference: str


class CustomerListItem(CustomerRead):
    """One row of the customers list: who, how often, and when last in touch."""

    conversation_count: int
    last_contact_at: datetime | None


class CustomerIdentifierOut(Schema):
    """Masked by default (MOB-SEC-43); full value only via the audited reveal."""

    id: UUID
    identifier_type: str
    masked: str
    verified: bool


class CustomerDetailRead(CustomerRead):
    identifiers: list[CustomerIdentifierOut] = []
    created_at: datetime


class IdentifierRevealOut(Schema):
    id: UUID
    identifier_type: str
    value: str

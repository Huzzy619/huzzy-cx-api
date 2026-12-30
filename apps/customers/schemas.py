"""Customer API contracts."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from ninja import Schema
from pydantic import EmailStr, Field


class CustomerCreate(Schema):
    display_name: str = Field(default="", max_length=200)
    external_reference: str = Field(default="", max_length=200)
    email: EmailStr | Literal[""] = ""
    phone: str = Field(default="", max_length=32)


class CustomerUpdate(Schema):
    """Only the fields that are sent change. A phone number is added, not replaced."""

    display_name: str = Field(default="", max_length=200)
    external_reference: str = Field(default="", max_length=200)
    email: EmailStr | Literal[""] = ""
    phone: str = Field(default="", max_length=32)


class CustomerRead(Schema):
    id: UUID
    display_name: str
    external_reference: str
    email: str = ""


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


class CrmPersonOut(Schema):
    """This customer's page in the business's own CRM."""

    crm: str
    name: str
    owner_name: str
    url: str


class CustomerDetailRead(CustomerRead):
    crm: CrmPersonOut | None = None
    identifiers: list[CustomerIdentifierOut] = []
    created_at: datetime


class IdentifierRevealOut(Schema):
    id: UUID
    identifier_type: str
    value: str


class ImportProblem(Schema):
    line: int
    reason: str
    cells: list[str]


class ImportResult(Schema):
    headers: list[str]
    # Our column, then the file's column that fills it ("" for none).
    columns: dict[str, str]
    new: int
    updated: int
    skipped: int
    problems: list[ImportProblem]
    # The skipped rows as CSV, with what is wrong with each.
    problem_file: str
    imported: bool


class ImportColumn(Schema):
    key: str
    label: str
    required: bool
    hint: str


class ImportGuide(Schema):
    columns: list[ImportColumn]
    template: str


class IdentityCheckIn(Schema):
    method: Literal["off", "phone", "code", "reference"]


class IdentityCheckOut(IdentityCheckIn):
    # Whether somebody chose, or this is still how every workspace starts.
    chosen: bool

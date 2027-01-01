"""Request and response shapes for the CRM connection endpoints."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from ninja import Schema
from pydantic import Field

CrmName = Literal["hubspot", "zoho"]


class CrmOut(Schema):
    provider: CrmName
    account_name: str
    status: Literal["connected", "error"]
    last_error: str
    log_conversations: bool
    add_new_people: bool
    # How many people Kora knows from the CRM, and whether it is still reading
    # them for the first time.
    people: int
    still_reading: bool
    read_to: datetime | None
    last_logged_at: datetime | None
    # Conversations somebody should look at.
    needs_you: int


class CrmState(Schema):
    crm: CrmOut | None
    # The CRMs that can be signed in to now. The rest are coming soon.
    ready: list[CrmName]


class SignInOut(Schema):
    url: str


class SignInAnswer(Schema):
    """What the CRM added to the address when it sent the person back."""

    state: str = Field(max_length=1000)
    code: str = Field(default="", max_length=2000)
    error: str = Field(default="", max_length=200)
    accounts_server: str = Field(default="", max_length=200)


class SwitchesIn(Schema):
    log_conversations: bool = True
    add_new_people: bool = False


class PersonChoice(Schema):
    id: UUID
    name: str
    owner_name: str
    url: str


class RecordOut(Schema):
    id: UUID
    interaction_id: UUID
    who: str
    channel: str
    status: str
    error: str
    created_at: datetime
    # Filled when the number belongs to several people.
    choices: list[PersonChoice]


class TryAgainIn(Schema):
    person_id: UUID | None = None

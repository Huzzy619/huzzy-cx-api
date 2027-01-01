"""What every CRM must be able to do.

To add another CRM, write one file with these methods and list it in
``apps.connections.providers``. Everything else (sign-in, reading people,
retries, the screens) is shared. ``test_crm_contract`` checks each one.
"""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol


@dataclass(frozen=True)
class SignIn:
    """What a completed sign-in gives us. ``secret`` is kept in the vault."""

    secret: dict
    expires_at: datetime
    account_id: str = ""
    account_name: str = ""


@dataclass(frozen=True)
class Person:
    outside_id: str
    name: str = ""
    email: str = ""
    # As written in the CRM. Kora tidies them.
    phones: list[str] = field(default_factory=list)
    owner_name: str = ""
    url: str = ""


@dataclass(frozen=True)
class PeoplePage:
    people: list[Person]
    # Blank on the last page.
    next_cursor: str = ""
    # Too much changed to read this way: read everyone instead.
    read_everyone: bool = False


@dataclass(frozen=True)
class Conversation:
    """One finished conversation, as the CRM should show it."""

    is_call: bool
    title: str
    body: str
    # Part of ``body``. Finds this entry again if an answer got lost.
    link: str
    inbound: bool
    answered: bool
    started_at: datetime
    seconds: int = 0
    from_number: str = ""
    to_number: str = ""


class CrmProvider(Protocol):
    """Every method raises the errors in ``apps.common.outside``."""

    name: str

    def is_ready(self) -> bool:
        """Whether Kora is registered with this CRM, so people can sign in."""

        ...

    def sign_in_url(self, *, state: str, return_to: str) -> str: ...

    async def finish_sign_in(self, *, answer: dict, return_to: str) -> SignIn: ...

    async def renew(self, secret: dict) -> SignIn: ...

    async def people(
        self, secret: dict, *, since: datetime | None, cursor: str
    ) -> PeoplePage:
        """One page of people, all of them or those changed ``since``."""

        ...

    async def add_person(self, secret: dict, *, name: str, phone: str) -> Person: ...

    async def find_conversation(
        self, secret: dict, *, person_id: str, conversation: Conversation
    ) -> str:
        """The ID of an entry added earlier, or ""."""

        ...

    async def add_conversation(
        self, secret: dict, *, person_id: str, conversation: Conversation
    ) -> str: ...

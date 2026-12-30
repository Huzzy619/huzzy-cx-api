"""What every help desk connection can do, and how it reports a problem.

Providers talk to the help desk and nothing else: no database writes. The four
errors matter, because they decide whether a ticket is sent again.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum

from apps.common.outside import (  # noqa: F401 - used by every provider
    DeliveryError,
    RefusedError,
    SignInRefusedError,
    UnavailableError,
    UnclearError,
)


@dataclass(frozen=True)
class OutgoingTicket:
    reference: str
    subject: str
    description: str
    created_at: datetime
    type_name: str = ""
    answers: list[dict] = field(default_factory=list)
    # {"name": "", "phone": "", "email": ""}
    contact: dict = field(default_factory=dict)
    # A stable ID for a customer with no phone or email.
    contact_key: str = ""
    channel: str = "voice"
    destination: dict = field(default_factory=dict)
    # For the team only. The customer must never see these.
    private_lines: list[str] = field(default_factory=list)
    conversation_url: str = ""

    @property
    def tagged_subject(self) -> str:
        """The subject with Kora's reference, so a sent ticket can be found."""

        return f"{self.subject} [{marker(self.reference)}]"


def marker(reference: str) -> str:
    return f"Kora {reference}"


class TicketStatus(StrEnum):
    """Kora's four statuses. Every help desk's own statuses map onto them."""

    OPEN = "open"
    PENDING = "pending"
    RESOLVED = "resolved"
    CLOSED = "closed"


@dataclass(frozen=True)
class TicketState:
    """How a ticket is going in the help desk."""

    number: str
    status: TicketStatus
    # The help desk's own word for it ("Waiting on Third Party"), for the team.
    label: str
    changed_at: datetime | None = None


@dataclass(frozen=True)
class Changes:
    states: list[TicketState]
    # Set when there was too much to read at once: carry on from here next time.
    more_after: datetime | None = None


@dataclass(frozen=True)
class SentTicket:
    # What people call it in the help desk ("90412"). Blank when unknown.
    number: str = ""
    url: str = ""
    state: TicketState | None = None


class HelpDeskProvider(ABC):
    """The one interface every help desk follows.

    Required: ``clean_account`` and ``create``. The rest is optional, and the
    ``can_…`` flags say what a help desk supports. Web APIs should start from
    ``ApiHelpDeskProvider``.
    """

    # Whether the business pastes an API key.
    takes_key = False
    # Whether an accepted ticket proves it arrived. If not, a code is typed in.
    proves_arrival = True
    # Whether ``find`` works, so an unclear send can be settled by looking.
    can_find = False
    # Whether a ticket's progress can be read back.
    can_follow = False

    def __init__(self, connection, secret: dict | None = None) -> None:
        self.connection = connection
        self.secret = secret or {}

    @classmethod
    @abstractmethod
    def clean_account(cls, value: str) -> str:
        """The address as we keep it, or a ``ValidationError`` people can act on."""

    async def check(self) -> None:  # noqa: B027 - optional
        """Raise a ``DeliveryError`` when the sign-in details don't work."""

    async def options(self) -> dict:
        """The help desk's own lists to choose from: groups, types, priorities."""

        return {}

    @abstractmethod
    async def create(self, ticket: OutgoingTicket) -> SentTicket: ...

    async def find(self, ticket: OutgoingTicket) -> SentTicket | None:
        """The ticket from an earlier attempt, or None when it isn't there."""

        raise NotImplementedError

    async def changed_since(self, since: datetime) -> Changes:
        """Tickets changed since then. May include tickets Kora didn't raise."""

        raise NotImplementedError

    async def state_of(self, number: str) -> TicketState | None:
        """One ticket right now, or None when it has been deleted."""

        raise NotImplementedError

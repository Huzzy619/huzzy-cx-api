"""Shared by every help desk that Kora talks to through a web API.

A new help desk (Zendesk, Jira, Zoho) subclasses ``ApiHelpDeskProvider`` and only
says what is different about it: its address, sign-in, ticket fields and
statuses. What an answer means for the ticket is decided here, once.
"""

import logging
from abc import abstractmethod

import httpx

from apps.common.db import release_db_connection
from apps.common.outside import check_sign_in_and_limits, json_of
from apps.tickets.providers.base import (
    DeliveryError,
    HelpDeskProvider,
    OutgoingTicket,
    RefusedError,
    SentTicket,
    UnavailableError,
    UnclearError,
)

logger = logging.getLogger(__name__)

_TIMEOUT = httpx.Timeout(20.0, connect=5.0)


def check_created(status: int, name: str, reason: str = "") -> None:
    """Whether a request to create a ticket worked, failed or can't be told."""

    check_sign_in_and_limits(status, name)

    if status == 408 or status >= 500:
        raise UnclearError(f"{name} had a problem while creating the ticket.")

    if status >= 400:
        raise RefusedError(
            (reason or f"{name} didn't accept this ticket (code {status}).")[:255]
        )


class ApiHelpDeskProvider(HelpDeskProvider):
    # Shown to people: "Freshdesk couldn't be reached."
    name: str
    sign_in_help = "Check the sign-in details."
    create_path: str

    @property
    @abstractmethod
    def base_url(self) -> str: ...

    @abstractmethod
    def sign_in(self) -> dict:
        """What httpx needs to sign in: ``{"auth": …}`` or ``{"headers": …}``."""

    @abstractmethod
    def ticket_body(self, ticket: OutgoingTicket) -> dict:
        """The new ticket in the help desk's own fields. Customers may see it."""

    @abstractmethod
    def read_ticket(self, body) -> SentTicket:
        """The ticket in the help desk's answer. ``number`` is blank if absent."""

    @abstractmethod
    async def add_private_note(self, number: str, ticket: OutgoingTicket) -> None:
        """Add what only the team may see."""

    def explain(self, response: httpx.Response) -> str:
        """Why it turned the ticket down, in plain words. Blank when unknown."""

        return ""

    async def create(self, ticket: OutgoingTicket) -> SentTicket:
        response = await self.send(
            "POST", self.create_path, json=self.ticket_body(ticket)
        )
        check_created(response.status_code, self.name, self.explain(response))
        sent = self.read_ticket(json_of(response))
        if not sent.number:
            raise UnclearError(f"{self.name}'s answer didn't include a ticket number.")

        try:
            await self.add_private_note(sent.number, ticket)
        except DeliveryError:
            # The ticket exists by now, so a lost note must not fail it.
            logger.warning("ticket note not added reference=%s", ticket.reference)

        return sent

    async def read(self, path: str, **params):
        """The answer to a question that changes nothing in the help desk."""

        response = await self.send("GET", path, params=params)
        if response.status_code >= 400:
            raise UnavailableError(f"{self.name} couldn't answer right now.")

        return json_of(response)

    async def read_optional(self, path: str, **params) -> list:
        """A list this sign-in may not be allowed to read. Empty if it isn't."""

        try:
            rows = await self.read(path, **params)
        except DeliveryError:
            return []
        return rows if isinstance(rows, list) else []

    async def send(self, method: str, path: str, **kwargs) -> httpx.Response:
        await release_db_connection()

        try:
            async with httpx.AsyncClient(
                timeout=_TIMEOUT,
                base_url=self.base_url,
                headers={"Accept": "application/json"},
            ) as client:
                response = await client.request(
                    method, path, **self.sign_in(), **kwargs
                )
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as exc:
            raise UnavailableError(f"{self.name} couldn't be reached.") from exc
        except httpx.HTTPError as exc:
            raise UnclearError(f"{self.name} didn't answer in time.") from exc

        check_sign_in_and_limits(
            response.status_code,
            self.name,
            sign_in_help=self.sign_in_help,
            retry_after=response.headers.get("Retry-After", ""),
        )

        return response

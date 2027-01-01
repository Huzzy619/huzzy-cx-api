"""Freshdesk, through its v2 API (https://developers.freshdesk.com/api/)."""

import re
from datetime import datetime, timedelta
from html import escape

import httpx

from apps.common.exceptions import ValidationError
from apps.tickets.providers.api import ApiHelpDeskProvider, json_of
from apps.tickets.providers.base import (
    Changes,
    OutgoingTicket,
    RefusedError,
    SentTicket,
    TicketState,
    TicketStatus,
    UnavailableError,
    UnclearError,
    marker,
)

_OPEN = 2
_LOW = 1
_SOURCES = {"voice": 3, "webchat": 7, "whatsapp": 7}
_SOURCE_PORTAL = 2
PRIORITIES = [
    {"value": 1, "label": "Low"},
    {"value": 2, "label": "Medium"},
    {"value": 3, "label": "High"},
    {"value": 4, "label": "Urgent"},
]
# Freshdesk's own statuses. A business can add more, with numbers above these.
_STATUSES = {
    2: (TicketStatus.OPEN, "Open"),
    3: (TicketStatus.PENDING, "Pending"),
    4: (TicketStatus.RESOLVED, "Resolved"),
    5: (TicketStatus.CLOSED, "Closed"),
    6: (TicketStatus.PENDING, "Waiting on Customer"),
    7: (TicketStatus.PENDING, "Waiting on Third Party"),
}
_PAGE = 100
# Recent tickets read when looking for an earlier attempt.
_FIND_PAGES = 5
_CHANGE_PAGES = 10
_ADDRESS = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}\.freshdesk\.com$")


class FreshdeskProvider(ApiHelpDeskProvider):
    name = "Freshdesk"
    sign_in_help = "Check the API key, and that its owner can create tickets."
    create_path = "/tickets"
    takes_key = True
    can_find = True
    can_follow = True

    @classmethod
    def clean_account(cls, value: str) -> str:
        """ "https://Acme.freshdesk.com/a/" or "acme" -> "acme.freshdesk.com"."""

        text = value.strip().lower()
        text = re.sub(r"^https?://", "", text).split("/", 1)[0]
        if text and "." not in text:
            text = f"{text}.freshdesk.com"

        if not _ADDRESS.match(text):
            raise ValidationError(
                "Enter your Freshdesk address, for example acme.freshdesk.com."
            )

        return text

    @property
    def base_url(self) -> str:
        return f"https://{self.connection.account}/api/v2"

    def sign_in(self) -> dict:
        return {"auth": (str(self.secret.get("api_key") or ""), "X")}

    async def check(self) -> None:
        response = await self.send("GET", "/agents/me")
        if response.status_code != 200:
            raise UnavailableError(
                "We couldn't find a Freshdesk account at this address."
            )

    async def options(self) -> dict:
        return {
            "groups": await self._groups(),
            "types": await self._types(),
            "priorities": PRIORITIES,
        }

    # --- Sending ---------------------------------------------------------------

    def ticket_body(self, ticket: OutgoingTicket) -> dict:
        body = {
            "subject": ticket.tagged_subject[:255],
            "description": _description(ticket),
            "status": _OPEN,
            "priority": ticket.destination.get("priority") or _LOW,
            "source": _SOURCES.get(ticket.channel, _SOURCE_PORTAL),
            "tags": ["kora"],
            **_requester(ticket),
        }

        if ticket.destination.get("group"):
            body["group_id"] = ticket.destination["group"]
        if ticket.destination.get("type"):
            body["type"] = ticket.destination["type"]

        return body

    def read_ticket(self, body) -> SentTicket:
        number = str(body.get("id") or "") if isinstance(body, dict) else ""
        if not number:
            return SentTicket()

        return SentTicket(
            number=number,
            url=f"https://{self.connection.account}/a/tickets/{number}",
            state=_state(body, {}),
        )

    def explain(self, response: httpx.Response) -> str:
        return _explain(response)

    async def add_private_note(self, number: str, ticket: OutgoingTicket) -> None:
        note = "<br>".join(escape(line) for line in ticket.private_lines)

        if ticket.conversation_url:
            link = escape(ticket.conversation_url, quote=True)
            note += f'<br><a href="{link}">Open the conversation in Kora</a>'

        if not note:
            return

        response = await self.send(
            "POST", f"/tickets/{number}/notes", json={"body": note, "private": True}
        )
        if response.status_code >= 400:
            raise RefusedError("Freshdesk didn't accept the note.")

    async def find(self, ticket: OutgoingTicket) -> SentTicket | None:
        since = ticket.created_at - timedelta(minutes=5)
        for page in range(1, _FIND_PAGES + 1):
            rows = await self._tickets(since, page=page, order_by="created_at")
            for row in rows:
                if marker(ticket.reference) in str(row.get("subject") or ""):
                    return self.read_ticket(row)

            if len(rows) < _PAGE:
                return None

        raise UnclearError("There were too many recent tickets to look through.")

    # --- Following -------------------------------------------------------------

    async def changed_since(self, since: datetime) -> Changes:
        found: list[dict] = []
        complete = False
        for page in range(1, _CHANGE_PAGES + 1):
            rows = await self._tickets(since, page=page, order_by="updated_at")
            found += rows

            if len(rows) < _PAGE:
                complete = True
                break

        labels = await self._custom_labels(found)
        states = [state for row in found if (state := _state(row, labels))]

        if complete:
            return Changes(states)

        times = [state.changed_at for state in states if state.changed_at]
        return Changes(states, more_after=max(times, default=None))

    async def state_of(self, number: str) -> TicketState | None:
        response = await self.send("GET", f"/tickets/{number}")
        if response.status_code == 404:
            # A wrong address answers 404 too, and must not look like a deletion.
            await self.check()
            return None

        row = json_of(response)
        if response.status_code >= 400 or not isinstance(row, dict):
            raise UnavailableError("Freshdesk couldn't show this ticket.")
        if row.get("deleted") or row.get("spam"):
            return None

        state = _state(row, await self._custom_labels([row]))
        if state is None:
            raise UnavailableError("Freshdesk couldn't show this ticket.")

        return state

    async def _tickets(
        self, since: datetime, *, page: int, order_by: str
    ) -> list[dict]:
        rows = await self.read(
            "/tickets",
            updated_since=since.strftime("%Y-%m-%dT%H:%M:%SZ"),
            order_by=order_by,
            order_type="asc",
            per_page=_PAGE,
            page=page,
        )
        if not isinstance(rows, list):
            raise UnavailableError("Freshdesk couldn't list its tickets.")

        return [row for row in rows if isinstance(row, dict)]

    async def _custom_labels(self, rows: list[dict]) -> dict[str, str]:
        """The names of the business's own statuses, only when one is in use."""

        used = {row.get("status") for row in rows} - {None}
        if used <= _STATUSES.keys():
            return {}

        labels = {}
        for field in await self.read_optional("/ticket_fields", type="default_status"):
            choices = field.get("choices") if isinstance(field, dict) else None
            if not isinstance(choices, dict):
                continue

            for number, names in choices.items():
                first = names[0] if isinstance(names, list) and names else names
                labels[str(number)] = str(first)

        return labels

    # --- Choices ---------------------------------------------------------------

    async def _groups(self) -> list[dict]:
        rows = await self.read_optional("/groups", per_page=_PAGE)
        return [
            {"value": row["id"], "label": str(row.get("name") or row["id"])}
            for row in rows
            if isinstance(row, dict) and row.get("id")
        ]

    async def _types(self) -> list[dict]:
        rows = await self.read_optional("/ticket_fields", type="default_ticket_type")
        choices: list = []
        for row in rows:
            found = row.get("choices") if isinstance(row, dict) else None
            choices += list(found) if isinstance(found, (list, dict)) else []

        return [{"value": str(c), "label": str(c)} for c in choices]


def _state(row: dict, labels: dict[str, str]) -> TicketState | None:
    number, code = row.get("id"), row.get("status")
    if not number or not isinstance(code, int):
        return None

    # A status the business added is not finished, whatever it is called.
    status, label = _STATUSES.get(
        code, (TicketStatus.OPEN, labels.get(str(code)) or "In progress")
    )
    return TicketState(
        number=str(number),
        status=status,
        label=label,
        changed_at=_time(row.get("updated_at")),
    )


def _time(value) -> datetime | None:
    try:
        found = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return found if found.tzinfo else None


def _requester(ticket: OutgoingTicket) -> dict:
    contact = ticket.contact
    name = contact.get("name") or contact.get("phone") or "Unknown caller"

    if contact.get("email"):
        return {"email": contact["email"], "name": name}
    if contact.get("phone"):
        # Freshdesk needs a name with a phone number.
        return {"phone": contact["phone"], "name": name}

    return {"unique_external_id": ticket.contact_key, "name": name}


def _description(ticket: OutgoingTicket) -> str:
    parts = [f"<p>{escape(ticket.description)}</p>".replace("\n", "<br>")]
    for row in ticket.answers:
        question, answer = escape(row["question"]), escape(row["answer"])
        parts.append(f"<p><b>{question}</b><br>{answer}</p>")

    parts.append(f"<p>Reference: {escape(ticket.reference)}</p>")
    return "".join(parts)


def _explain(response: httpx.Response) -> str:
    """ "Freshdesk needs a value for “cf_store”." from its validation errors."""

    body = json_of(response)
    errors = body.get("errors") if isinstance(body, dict) else None
    reasons = []
    for row in (errors or [])[:3]:
        if not isinstance(row, dict):
            continue

        name = str(row.get("field") or "a field").replace("_", " ")

        if row.get("code") == "missing_field":
            reasons.append(f"it needs a value for “{name}”")
        else:
            reasons.append(f"“{name}”: {str(row.get('message') or 'not accepted')}")

    if not reasons:
        return "Freshdesk didn't accept this ticket."

    return f"Freshdesk didn't accept this ticket: {'; '.join(reasons)}."

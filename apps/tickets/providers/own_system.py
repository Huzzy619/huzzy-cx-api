"""The business's own system, through a tool it has already connected."""

from typing import Any

import httpx

from apps.common.exceptions import KoraError, PermissionDeniedError, ValidationError
from apps.integrations.models import IntegrationSource, ToolDefinition
from apps.integrations.services.tools.transports import call_mcp, call_openapi
from apps.tickets.providers.api import check_created
from apps.tickets.providers.base import (
    HelpDeskProvider,
    OutgoingTicket,
    RefusedError,
    SentTicket,
    SignInRefusedError,
    UnavailableError,
    UnclearError,
)

_TIMEOUT_SECONDS = 20.0

# What a field of the business's own system can be filled with.
KORA_FIELDS = {
    "subject": "Subject",
    "description": "Description and answers",
    "reference": "Kora reference",
    "ticket_type": "Ticket type",
    "customer_name": "Customer name",
    "customer_phone": "Customer phone",
    "customer_email": "Customer email",
    "conversation_url": "Link to the conversation",
}
_NUMBER_KEYS = ("ticket_number", "number", "reference", "ticket_id", "key", "id")
_URL_KEYS = ("url", "html_url", "link", "web_url")


def usable(tool: ToolDefinition | None) -> bool:
    return (
        tool is not None
        and tool.status == ToolDefinition.Status.ENABLED
        and tool.action_tier == ToolDefinition.ActionTier.WRITE
    )


def check_field_map(tool: ToolDefinition, field_map: dict) -> dict:
    """Every required field needs something to fill it with."""

    schema = tool.input_schema or {}
    properties = schema.get("properties") or {}
    cleaned = {}
    for name, rule in field_map.items():
        if name not in properties or not isinstance(rule, dict):
            continue
        if rule.get("from") in KORA_FIELDS:
            cleaned[name] = {"from": rule["from"]}
        elif str(rule.get("value") or "").strip():
            text = str(rule["value"]).strip()
            _typed(name, text, properties[name])  # refuse "abc" for a number now
            cleaned[name] = {"value": text}

    missing = [n for n in schema.get("required") or [] if n not in cleaned]
    if missing:
        raise ValidationError(f"Choose what goes in: {', '.join(missing)}.")

    sources = {rule.get("from") for rule in cleaned.values()}
    if not sources & {"subject", "description"}:
        raise ValidationError("Send at least the subject or the description.")

    return cleaned


class OwnSystemProvider(HelpDeskProvider):
    @classmethod
    def clean_account(cls, value: str) -> str:
        """The name of the connected system."""

        return value[:255]

    async def create(self, ticket: OutgoingTicket) -> SentTicket:
        tool = self.connection.tool
        if not usable(tool):
            raise UnavailableError(
                "The tool that creates tickets is switched off under Sources & tools."
            )

        source = tool.source
        # People wait seconds for a lookup; a ticket is sent in the background.
        source.timeout_seconds = _TIMEOUT_SECONDS
        parameters = self._parameters(tool, ticket)

        try:
            if source.source_type == IntegrationSource.SourceType.MCP:
                status, body = await call_mcp(source, tool, parameters)
            else:
                status, body = await call_openapi(
                    source,
                    tool,
                    parameters,
                    trusted=self._link_fields(),
                    idempotency_key=f"kora-{ticket.reference}",
                )
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            raise UnavailableError("Your system couldn't be reached.") from exc
        except httpx.HTTPError as exc:
            raise UnclearError("Your system didn't answer in time.") from exc
        except PermissionDeniedError as exc:
            raise SignInRefusedError("Your system refused the sign-in.") from exc
        except KoraError as exc:
            raise UnclearError("Your system's answer couldn't be read.") from exc

        check_created(status, "Your system")
        return SentTicket(number=_first(body, _NUMBER_KEYS), url=_link(body))

    def _link_fields(self) -> frozenset[str]:
        return frozenset(
            name
            for name, rule in self.connection.field_map.items()
            if rule.get("from") == "conversation_url"
        )

    def _parameters(self, tool: ToolDefinition, ticket: OutgoingTicket) -> dict:
        """Fill the customer's ticket tool from its field map.

        Each field takes a ticket value or a fixed one. A missing required value is
        refused with the field's name, which is clearer than their system's error.
        """

        values = {
            "subject": ticket.subject,
            "description": _description(ticket),
            "reference": ticket.reference,
            "ticket_type": ticket.type_name,
            "customer_name": ticket.contact.get("name") or "",
            "customer_phone": ticket.contact.get("phone") or "",
            "customer_email": ticket.contact.get("email") or "",
            "conversation_url": ticket.conversation_url,
        }

        schema = tool.input_schema or {}
        properties = schema.get("properties") or {}
        required = set(schema.get("required") or [])
        parameters = {}
        for name, rule in self.connection.field_map.items():
            if "from" in rule:
                value: Any = values.get(rule["from"], "")
                if value == "" and name in required:
                    label = str(KORA_FIELDS.get(rule["from"], rule["from"])).lower()
                    raise RefusedError(f"Your system needs this: {label}.")
            else:
                value = _typed(name, rule.get("value"), properties.get(name) or {})

            if value != "":
                parameters[name] = value

        return parameters


def _description(ticket: OutgoingTicket) -> str:
    answers = [f"{row['question']}\n{row['answer']}" for row in ticket.answers]
    return "\n\n".join([ticket.description, *answers])


def _typed(name: str, text, schema: dict) -> Any:
    kind = schema.get("type")

    try:
        if kind == "integer":
            return int(text)
        if kind == "number":
            return float(text)
    except (TypeError, ValueError) as exc:
        raise ValidationError(f"“{name}” must be a number.") from exc

    if kind == "boolean":
        return str(text).lower() in {"true", "yes", "1"}

    return text


def _first(body: Any, keys: tuple[str, ...]) -> str:
    """The first of ``keys`` in the answer, also one level down ({"ticket": …})."""

    if not isinstance(body, dict):
        return ""

    for candidate in [body, *(v for v in body.values() if isinstance(v, dict))]:
        for key in keys:
            value = candidate.get(key)
            if isinstance(value, (str, int)) and not isinstance(value, bool) and value:
                return str(value)[:255]

    return ""


def _link(body: Any) -> str:
    url = _first(body, _URL_KEYS)
    return url if url.startswith("https://") else ""

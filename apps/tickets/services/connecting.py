"""Connect, test and disconnect a business's help desk.

Nothing is sent to a help desk until one test ticket has arrived.
"""

import hashlib
import hmac
import secrets
from dataclasses import dataclass

from asgiref.sync import sync_to_async
from django.utils import timezone

from apps.common.cache import cache
from apps.common.db import atomic_core
from apps.common.exceptions import (
    NotFoundError,
    RateLimitedError,
    ValidationError,
)
from apps.identity.models import User
from apps.integrations.models import SupportCase, ToolDefinition
from apps.integrations.services.security.vault import delete_secret, store_secret
from apps.organisations.models import Organisation
from apps.tickets.models import HelpDeskConnection
from apps.tickets.providers import (
    own_system,
    provider_class,
    provider_for,
    provider_with,
)
from apps.tickets.providers.base import DeliveryError, OutgoingTicket
from apps.tickets.repositories import help_desk_repository, ticket_repository

Provider = HelpDeskConnection.Provider
Status = HelpDeskConnection.Status

_CODE_SECONDS = 60 * 60
_CODE_TRIES = 5
_TEST_PAUSE_SECONDS = 20


@dataclass(frozen=True)
class HelpDeskDetails:
    provider: str
    account: str = ""
    api_key: str = ""
    tool_id: object = None
    field_map: dict | None = None


async def get_help_desk(organisation_id) -> HelpDeskConnection | None:
    return await help_desk_repository.for_organisation(organisation_id)


async def _connected(organisation_id) -> HelpDeskConnection:
    connection = await get_help_desk(organisation_id)
    if connection is None:
        raise NotFoundError("No help desk is connected.")

    return connection


async def save_help_desk(
    *, organisation_id, user_id, details: HelpDeskDetails
) -> HelpDeskConnection:
    """Check the details with the help desk, then keep them."""

    current = await get_help_desk(organisation_id)
    if current is not None and current.provider != details.provider:
        raise ValidationError(
            f"Disconnect {current.get_provider_display()} before connecting another."
        )

    values: dict = {"provider": details.provider}
    secret: dict | None = None
    kind = provider_class(details.provider)
    account = details.account

    if details.provider == Provider.OWN_SYSTEM:
        tool = await _ticket_tool(organisation_id, details.tool_id)
        account = tool.source.name
        values["tool_id"] = tool.pk
        values["field_map"] = own_system.check_field_map(tool, details.field_map or {})

    values["account"] = kind.clean_account(account)

    if kind.takes_key:
        secret = await _checked_key(
            current, details.provider, values["account"], details.api_key
        )

    same_place = (
        current is not None
        and current.account == values["account"]
        and current.tool_id == values.get("tool_id")
        and current.status != Status.DRAFT
    )

    # A new key for the same place needs no new test ticket.
    values["status"] = (
        Status.CONNECTED
        if same_place and details.provider != Provider.OWN_SYSTEM
        else Status.DRAFT
    )

    values["last_error"] = ""
    if current is None or current.account != values["account"]:
        # Another account has its own tickets: start following from scratch.
        values["followed_to"] = None

    await _store(
        organisation_id=organisation_id, user_id=user_id, values=values, secret=secret
    )
    connection = await _connected(organisation_id)
    if connection.status == Status.CONNECTED:
        await send_waiting(organisation_id)

    return connection


async def _checked_key(
    current, provider: str, account: str, api_key: str
) -> dict | None:
    """The new key once the help desk accepts it, or None to keep the saved one."""

    name = Provider(provider).label
    api_key = api_key.strip()
    if api_key:
        secret = {"api_key": api_key}
        trial = HelpDeskConnection(provider=provider, account=account)
        await _or_explain(provider_with(trial, secret).check())

        return secret

    if current is None or not current.vault_secret_ref:
        raise ValidationError(f"Paste your {name} API key.")
    if current.account != account:
        raise ValidationError(f"Paste the API key for this {name} address.")

    await _or_explain((await provider_for(current)).check())
    return None


async def _ticket_tool(organisation_id, tool_id) -> ToolDefinition:
    tool = (
        await ToolDefinition.objects.select_related("source")
        .filter(organisation_id=organisation_id, pk=tool_id)
        .afirst()
    )
    if tool is None or not own_system.usable(tool):
        raise ValidationError("Choose the tool that creates tickets in your system.")

    return tool


@atomic_core
def _store(*, organisation_id, user_id, values: dict, secret: dict | None) -> None:
    organisation = Organisation.objects.select_for_update().get(pk=organisation_id)
    connection = HelpDeskConnection.objects.filter(organisation=organisation).first()
    if connection is None:
        connection = HelpDeskConnection(organisation=organisation)

    if secret is not None:
        delete_secret(organisation_id=organisation_id, ref=connection.vault_secret_ref)
        connection.vault_secret_ref = store_secret(
            organisation=organisation, payload=secret
        )

    for name, value in values.items():
        setattr(connection, name, value)

    connection.connected_by_id = user_id
    connection.save()


async def disconnect(organisation_id) -> None:
    await _connected(organisation_id)
    await _remove(organisation_id=organisation_id)


@atomic_core
def _remove(*, organisation_id) -> None:
    connection = HelpDeskConnection.objects.select_for_update().get(
        organisation_id=organisation_id
    )
    delete_secret(organisation_id=organisation_id, ref=connection.vault_secret_ref)

    # Nothing is left to send them to. They stay in Kora and can be sent later.
    SupportCase.objects.filter(
        organisation_id=organisation_id,
        delivery_status=SupportCase.Delivery.SENDING,
        claimed_until__isnull=True,
    ).update(delivery_status=SupportCase.Delivery.KEPT, delivery_error="")

    connection.delete()


async def options(organisation_id) -> dict:
    """The groups, types and priorities to choose from, straight from the desk."""

    connection = await get_help_desk(organisation_id)
    if connection is None:
        return {}

    return await _or_explain((await provider_for(connection)).options())


async def ticket_tools(organisation_id) -> list[ToolDefinition]:
    """The connected tools that could create a ticket."""

    rows = ToolDefinition.objects.select_related("source").filter(
        organisation_id=organisation_id,
        status=ToolDefinition.Status.ENABLED,
        action_tier=ToolDefinition.ActionTier.WRITE,
    )
    return [row async for row in rows.order_by("source__name", "name")]


@dataclass(frozen=True)
class TestOutcome:
    connection: HelpDeskConnection
    number: str = ""
    url: str = ""
    # Email only: the code in the test ticket has to be typed in.
    needs_code: bool = False


async def send_test_ticket(*, organisation_id, user_id) -> TestOutcome:
    connection = await _connected(organisation_id)
    user = await User.objects.aget(pk=user_id)

    if not await cache.aadd(
        f"help-desk-test:{organisation_id}", 1, _TEST_PAUSE_SECONDS
    ):
        raise RateLimitedError("Wait a few seconds before sending another test.")

    code = "".join(str(secrets.randbelow(10)) for _ in range(6))
    proves_arrival = provider_class(connection.provider).proves_arrival
    needs_code = not proves_arrival and connection.status == Status.DRAFT
    description = "This is a test from Kora. You can close or delete it."

    if needs_code:
        description += f"\n\nYour code is {code}. Type it in Kora to finish connecting."

    sent = await _or_explain(
        (await provider_for(connection)).create(
            OutgoingTicket(
                reference=f"test {secrets.token_hex(3)}",
                subject="Test ticket from Kora",
                description=description,
                created_at=timezone.now(),
                type_name="Test",
                contact={"name": user.full_name, "email": user.email, "phone": ""},
                contact_key="kora-test",
                channel="",
            )
        )
    )

    if needs_code:
        await cache.aset(_code_key(connection), {"code": _digest(code)}, _CODE_SECONDS)
    else:
        await _mark_working(connection)

    return TestOutcome(
        connection=connection, number=sent.number, url=sent.url, needs_code=needs_code
    )


async def confirm_code(*, organisation_id, code: str) -> HelpDeskConnection:
    connection = await _connected(organisation_id)
    key = _code_key(connection)
    saved = await cache.aget(key)
    if not saved:
        raise ValidationError("That code has expired. Send another test ticket.")

    # Counted on its own key, so tries sent at the same moment all count.
    tries_key = f"{key}:{saved['code'][:12]}:tries"
    await cache.aadd(tries_key, 0, _CODE_SECONDS)

    if await cache.aincr(tries_key) > _CODE_TRIES:
        await cache.adelete(key)
        raise ValidationError("Too many tries. Send another test ticket.")

    if not hmac.compare_digest(saved["code"], _digest(code)):
        raise ValidationError("That code isn't right. Check the test ticket.")

    await cache.adelete(key)
    await _mark_working(connection)

    return connection


def _code_key(connection: HelpDeskConnection) -> str:
    # The address is part of the key: a code only proves the inbox it was sent to.
    place = hashlib.sha256(connection.account.encode()).hexdigest()[:16]
    return f"help-desk-code:{connection.pk}:{place}"


def _digest(code: str) -> str:
    return hashlib.sha256("".join(code.split()).encode()).hexdigest()


async def _mark_working(connection: HelpDeskConnection) -> None:
    connection.status = Status.CONNECTED
    connection.last_error = ""
    connection.last_sent_at = timezone.now()
    await connection.asave(
        update_fields=["status", "last_error", "last_sent_at", "updated_at"]
    )
    await send_waiting(connection.organisation_id)


async def send_waiting(organisation_id) -> None:
    """Send what was held back while the connection was broken."""

    from workers.ticket_tasks import send_ticket

    waiting = ticket_repository.filter(
        organisation_id=organisation_id, delivery_status=SupportCase.Delivery.SENDING
    )
    async for ticket_id in waiting.values_list("id", flat=True)[:200]:
        await sync_to_async(send_ticket.delay)(str(ticket_id))


async def _or_explain(call):
    """Turn a help desk's problem into an answer for the person at the screen."""

    try:
        return await call
    except DeliveryError as exc:
        raise _HelpDeskProblem(exc.message) from exc


class _HelpDeskProblem(ValidationError):
    code = "help_desk_problem"

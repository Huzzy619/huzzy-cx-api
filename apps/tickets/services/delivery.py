"""Send saved tickets to the business's help desk, once each.

A worker claims a ticket before sending it, so two workers can't both send it.
When an answer never came back the ticket may already exist, so the next
attempt looks for it first. Where that isn't possible, a person decides.
"""

import logging
from datetime import timedelta

from django.conf import settings
from django.db.models import Q
from django.utils import timezone

from apps.common.db import atomic_core
from apps.common.exceptions import KoraError, NotFoundError, ValidationError
from apps.integrations.models import SupportCase
from apps.tickets.models import HelpDeskConnection
from apps.tickets.providers import provider_for
from apps.tickets.providers.base import (
    OutgoingTicket,
    RefusedError,
    SentTicket,
    SignInRefusedError,
    UnavailableError,
    UnclearError,
)
from apps.tickets.repositories import ticket_repository
from apps.tickets.services.outage import mark_broken

logger = logging.getLogger(__name__)

# Longer than the slowest send, so a live worker never loses its claim.
_CLAIM = timedelta(minutes=5)
# About a day of trying, then a person is asked.
_WAITS = [30, 120, 600, 1800, 3600] + [3600 * 4] * 6
_UNCLEAR_WAIT = 60
_UNKNOWN = "Something went wrong while sending this ticket."

Delivery = SupportCase.Delivery


async def due_tickets(limit: int = 100) -> list[str]:
    return [str(pk) for pk in await ticket_repository.due_ids(limit)]


async def deliver_ticket(ticket_id) -> str:
    """Send one ticket if it is due. Returns where it ended up."""

    ticket = await _claim(ticket_id=ticket_id)
    if ticket is None:
        return "not_due"

    connection = await HelpDeskConnection.objects.select_related("tool__source").aget(
        organisation_id=ticket.organisation_id
    )

    try:
        provider = await provider_for(connection)
    except KoraError:
        return await _wait_for_fix(
            ticket,
            connection,
            "The saved sign-in details can't be read.",
            ticket.maybe_sent,
        )

    outgoing = outgoing_ticket(ticket)
    # What we'd be left with if the next call never answers.
    maybe_sent = ticket.maybe_sent

    try:
        if maybe_sent:
            sent = await _find(provider, outgoing)
            if sent is not None:
                return await _sent(ticket, connection, sent)

            maybe_sent = False

        return await _sent(ticket, connection, await provider.create(outgoing))
    except SignInRefusedError as exc:
        return await _wait_for_fix(ticket, connection, exc.message, maybe_sent)
    except RefusedError as exc:
        return await _finish(ticket, Delivery.FAILED, error=exc.message)
    except UnavailableError as exc:
        return await _try_later(
            ticket, exc.message, maybe_sent=maybe_sent, wait=exc.retry_after
        )
    except UnclearError as exc:
        return await _unclear(ticket, provider.can_find, exc.message)
    except Exception:  # noqa: BLE001 - the ticket may exist, so never just resend
        logger.exception("ticket send broke ticket=%s", ticket.pk)
        return await _unclear(ticket, provider.can_find, _UNKNOWN)


async def _find(provider, outgoing: OutgoingTicket) -> SentTicket | None:
    if not provider.can_find:
        raise UnclearError("We couldn't confirm whether this ticket arrived.")
    return await provider.find(outgoing)


@atomic_core
def _claim(*, ticket_id) -> SupportCase | None:
    now = timezone.now()
    ticket = (
        SupportCase.objects.select_for_update(of=("self",), skip_locked=True)
        .filter(pk=ticket_id, delivery_status=Delivery.SENDING)
        .filter(Q(next_attempt_at__isnull=True) | Q(next_attempt_at__lte=now))
        .filter(Q(claimed_until__isnull=True) | Q(claimed_until__lte=now))
        .select_related("ticket_type", "customer", "interaction", "raised_by")
        .first()
    )
    if ticket is None:
        return None

    connection = HelpDeskConnection.objects.filter(
        organisation_id=ticket.organisation_id
    ).first()
    if connection is None:
        ticket.delivery_status = Delivery.KEPT
        ticket.save(update_fields=["delivery_status", "updated_at"])
        return None

    if connection.status != HelpDeskConnection.Status.CONNECTED:
        return None
    if ticket.claimed_until is not None:
        # The last worker stopped part-way through.
        ticket.maybe_sent = True

    ticket.claimed_until = now + _CLAIM
    ticket.attempts += 1
    ticket.provider = connection.provider
    ticket.provider_account = connection.account
    ticket.save(
        update_fields=[
            "claimed_until",
            "attempts",
            "maybe_sent",
            "provider",
            "provider_account",
            "updated_at",
        ]
    )

    return ticket


async def _finish(ticket: SupportCase, status: str, *, error="", **changes) -> str:
    """Record the outcome, unless another worker has taken over since."""

    await SupportCase.objects.filter(
        pk=ticket.pk, claimed_until=ticket.claimed_until
    ).aupdate(
        delivery_status=status,
        delivery_error=error[:255],
        claimed_until=None,
        updated_at=timezone.now(),
        **changes,
    )
    return status


async def _sent(ticket, connection, sent: SentTicket) -> str:
    await HelpDeskConnection.objects.filter(pk=connection.pk).aupdate(
        last_sent_at=timezone.now(), last_error=""
    )
    progress = {}

    if sent.state is not None:
        progress = {
            "status": sent.state.status,
            "external_status": sent.state.label[:100],
            "external_updated_at": sent.state.changed_at,
            "status_checked_at": timezone.now(),
        }

    return await _finish(
        ticket,
        Delivery.SENT,
        maybe_sent=False,
        next_attempt_at=None,
        external_reference=sent.number[:255],
        external_url=sent.url if len(sent.url) <= 512 else "",
        **progress,
    )


async def _try_later(ticket, error: str, *, maybe_sent: bool, wait=None) -> str:
    if ticket.attempts > len(_WAITS):
        return await _finish(
            ticket, Delivery.FAILED, error=error, maybe_sent=maybe_sent
        )

    seconds = max(wait or 0, _WAITS[ticket.attempts - 1])
    return await _finish(
        ticket,
        Delivery.SENDING,
        error=error,
        maybe_sent=maybe_sent,
        next_attempt_at=timezone.now() + timedelta(seconds=seconds),
    )


async def _unclear(ticket, can_find: bool, error: str) -> str:
    if can_find and ticket.attempts <= len(_WAITS):
        return await _try_later(ticket, error, maybe_sent=True, wait=_UNCLEAR_WAIT)
    return await _finish(ticket, Delivery.CHECK, error=error, maybe_sent=True)


async def _wait_for_fix(ticket, connection, error: str, maybe_sent: bool) -> str:
    """The sign-in is broken for every ticket: hold them all, tell people once."""

    status = await _finish(ticket, Delivery.SENDING, error=error, maybe_sent=maybe_sent)
    await mark_broken(connection, error)
    return status


def outgoing_ticket(ticket: SupportCase) -> OutgoingTicket:
    """The ticket as it is sent to a help desk.

    Who raised it and whether the customer was verified go in the private note,
    which the customer does not see.
    """

    interaction = ticket.interaction
    link = ""
    private = []

    if interaction is not None:
        base = settings.FRONTEND_URL.rstrip("/")
        link = f"{base}/app/interactions/{interaction.pk}"
        verified = "was" if interaction.customer_verified else "was not"
        private.append(f"The customer's identity {verified} verified.")

    who = ticket.raised_by.full_name if ticket.raised_by else "Kora's AI agent"
    private.insert(0, f"Raised by {who} in Kora.")
    kind = ticket.ticket_type

    return OutgoingTicket(
        reference=ticket.reference,
        subject=ticket.subject,
        description=ticket.description or ticket.subject,
        created_at=ticket.created_at,
        type_name=kind.name if kind else "",
        answers=ticket.answers,
        contact=ticket.contact,
        contact_key=f"kora-{ticket.customer_id or ticket.pk}",
        channel=interaction.channel if interaction else "",
        destination=kind.destination if kind else {},
        private_lines=private,
        conversation_url=link,
    )


# --- What a person can do ------------------------------------------------------


@atomic_core
def queue_again(*, organisation_id, ticket_id) -> SupportCase:
    """Send a ticket that didn't go, or that was only kept in Kora."""

    ticket = (
        SupportCase.objects.select_for_update()
        .filter(organisation_id=organisation_id, pk=ticket_id)
        .first()
    )
    if ticket is None:
        raise NotFoundError("Ticket not found.")
    if ticket.delivery_status in {Delivery.SENT, Delivery.SENDING}:
        return ticket
    if ticket.interaction is not None and ticket.interaction.is_simulation:
        raise ValidationError("This ticket is from a test, so it isn't sent.")

    connection = HelpDeskConnection.objects.filter(
        organisation_id=organisation_id
    ).first()
    if connection is None or connection.status == HelpDeskConnection.Status.DRAFT:
        raise ValidationError("Connect a help desk first.")

    if ticket.delivery_status == Delivery.CHECK or (
        (ticket.provider, ticket.provider_account)
        != (connection.provider, connection.account)
    ):
        # The person has looked, or it is going somewhere new.
        ticket.maybe_sent = False

    ticket.delivery_status = Delivery.SENDING
    ticket.provider = connection.provider
    ticket.delivery_error = ""
    ticket.attempts = 0
    ticket.next_attempt_at = None
    ticket.save()

    return ticket


@atomic_core
def mark_arrived(*, organisation_id, ticket_id, number: str) -> SupportCase:
    """A person found the ticket in the help desk."""

    ticket = (
        SupportCase.objects.select_for_update()
        .filter(organisation_id=organisation_id, pk=ticket_id)
        .first()
    )
    if ticket is None:
        raise NotFoundError("Ticket not found.")
    if ticket.delivery_status != Delivery.CHECK:
        raise ValidationError("This ticket doesn't need checking.")

    ticket.delivery_status = Delivery.SENT
    ticket.external_reference = number.strip()
    ticket.maybe_sent = False
    ticket.delivery_error = ""
    ticket.save()

    return ticket

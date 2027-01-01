"""Any help desk that turns email into tickets.

Kora can tell that the email was sent, not that a ticket was made from it.
"""

import smtplib
import socket

import httpx
from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.validators import validate_email

from apps.common.exceptions import ValidationError
from apps.notifications.messaging.exceptions import (
    ProviderError,
    ProviderNotConfiguredError,
)
from apps.tickets.providers.base import (
    HelpDeskProvider,
    OutgoingTicket,
    RefusedError,
    SentTicket,
    UnavailableError,
    UnclearError,
)

_NEVER_LEFT = (
    ConnectionError,
    socket.gaierror,
    httpx.ConnectError,
    httpx.ConnectTimeout,
    smtplib.SMTPConnectError,
)


class EmailProvider(HelpDeskProvider):
    proves_arrival = False

    @classmethod
    def clean_account(cls, value: str) -> str:
        address = value.strip().lower()

        try:
            validate_email(address)
        except DjangoValidationError as exc:
            raise ValidationError(
                "Enter the email address that turns email into tickets."
            ) from exc

        return address

    async def create(self, ticket: OutgoingTicket) -> SentTicket:
        from apps.notifications.messaging.email.handlers import base_sender
        from apps.notifications.messaging.email.mail import EmailSenderFactory

        sender = EmailSenderFactory.get_email_provider()
        # Many help desks take the customer from Reply-To.
        reply_to = ticket.contact.get("email") or None

        try:
            message_id = await sender.asend_email(
                subject=" ".join(ticket.tagged_subject.split()),
                recipient_list=[self.connection.account],
                context={"title": ticket.subject, "body": _body(ticket)},
                template_file_name="alerts/alert",
                reply_to_email=reply_to,
                reply_to_name=ticket.contact.get("name") if reply_to else None,
            )
        except ProviderNotConfiguredError as exc:
            raise UnavailableError("Kora can't send email at the moment.") from exc
        except ProviderError as exc:
            if isinstance(exc.__cause__, _NEVER_LEFT):
                raise UnavailableError("The email couldn't be sent.") from exc
            raise UnclearError("We couldn't confirm that the email was sent.") from exc

        if message_id == base_sender.SUPPRESSED_MESSAGE_ID:
            raise RefusedError("This address can't receive email.")

        return SentTicket()


def _body(ticket: OutgoingTicket) -> str:
    """Help desks may quote this back to the customer: nothing private here."""

    contact = ticket.contact
    lines = [ticket.description, ""]
    for row in ticket.answers:
        lines += [f"{row['question']}", f"{row['answer']}", ""]

    if ticket.type_name:
        lines.append(f"Type: {ticket.type_name}")

    for label, key in (("Customer", "name"), ("Phone", "phone"), ("Email", "email")):
        if contact.get(key):
            lines.append(f"{label}: {contact[key]}")

    lines.append(f"Reference: {ticket.reference}")

    if ticket.conversation_url:
        lines.append(f"Conversation: {ticket.conversation_url}")

    return "\n".join(lines)

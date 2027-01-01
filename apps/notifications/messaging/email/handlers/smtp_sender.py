"""Sends email through any SMTP server. The Gmail sender builds on it."""

import smtplib
import ssl
import uuid
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formataddr

from django.conf import settings

from apps.common.db import release_db_connection
from apps.notifications.messaging.email.handlers.base_sender import (
    TIMEOUT_SECONDS,
    BaseEmailSender,
    OutgoingEmail,
)
from apps.notifications.messaging.exceptions import (
    ProviderError,
    ProviderNotConfiguredError,
)


@dataclass(frozen=True)
class SmtpServer:
    host: str
    port: int
    # "ssl": TLS from the first byte (usually 465). "starttls": upgrade a plain
    # connection (usually 587). "none": no TLS, for a local relay only.
    security: str
    user: str
    password: str


class SmtpSender(BaseEmailSender):
    """Any SMTP server: SES, Postmark, SendGrid, Mailgun, a self-hosted relay."""

    name = "smtp"

    def server(self) -> SmtpServer:
        host = settings.EMAIL_SMTP_HOST
        if not host:
            raise ProviderNotConfiguredError("EMAIL_SMTP_HOST is not set.")

        security = settings.EMAIL_SMTP_SECURITY
        default_port = {"ssl": 465, "starttls": 587}.get(security, 25)

        return SmtpServer(
            host=host,
            port=settings.EMAIL_SMTP_PORT or default_port,
            security=security,
            user=settings.EMAIL_SMTP_USER,
            password=settings.EMAIL_SMTP_PASSWORD,
        )

    def build_message(self, message: OutgoingEmail) -> EmailMessage:
        email = EmailMessage()
        email["From"] = formataddr((message.from_name, message.from_email))
        email["To"] = ", ".join(message.recipient_list)
        email["Subject"] = message.subject
        email["Message-ID"] = f"<{uuid.uuid4()}@{message.from_email.split('@')[-1]}>"

        if message.reply_to_email:
            email["Reply-To"] = formataddr(
                (message.reply_to_name or "", message.reply_to_email)
            )

        email.set_content(message.text or "")

        if message.html:
            email.add_alternative(message.html, subtype="html")

        return email

    def deliver(self, message: OutgoingEmail) -> str:
        server = self.server()
        email = self.build_message(message)
        context = ssl.create_default_context()

        try:
            if server.security == "ssl":
                connection = smtplib.SMTP_SSL(
                    server.host, server.port, context=context, timeout=TIMEOUT_SECONDS
                )
            else:
                connection = smtplib.SMTP(
                    server.host, server.port, timeout=TIMEOUT_SECONDS
                )

            with connection as smtp:
                if server.security == "starttls":
                    smtp.starttls(context=context)
                if server.user:
                    smtp.login(server.user, server.password)

                smtp.send_message(email)
        except (smtplib.SMTPException, OSError) as exc:
            raise ProviderError(str(exc)) from exc

        return str(email["Message-ID"])

    async def adeliver(self, message: OutgoingEmail) -> str:
        import aiosmtplib

        server = self.server()
        email = self.build_message(message)

        try:
            await release_db_connection()
            await aiosmtplib.send(
                email,
                hostname=server.host,
                port=server.port,
                username=server.user or None,
                password=server.password or None,
                use_tls=server.security == "ssl",
                start_tls=server.security == "starttls",
                timeout=TIMEOUT_SECONDS,
            )
        except (aiosmtplib.SMTPException, OSError) as exc:
            raise ProviderError(str(exc)) from exc

        return str(email["Message-ID"])

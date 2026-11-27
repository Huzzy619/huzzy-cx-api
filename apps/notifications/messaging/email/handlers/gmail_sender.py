import smtplib
import ssl
import uuid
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

SMTP_HOST = "smtp.gmail.com"
SMTP_PORT = 465


class GmailSender(BaseEmailSender):
    name = "gmail"

    def _credentials(self) -> tuple[str, str]:
        user = str(getattr(settings, "DEFAULT_FROM_EMAIL", "") or "")
        password = str(getattr(settings, "EMAIL_PASSWORD", "") or "")
        if not user or not password:
            raise ProviderNotConfiguredError("EMAIL_PASSWORD is not set.")
        return user, password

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
        user, password = self._credentials()
        email = self.build_message(message)
        context = ssl.create_default_context()
        try:
            with smtplib.SMTP_SSL(
                SMTP_HOST, SMTP_PORT, context=context, timeout=TIMEOUT_SECONDS
            ) as smtp:
                smtp.login(user, password)
                smtp.send_message(email)
        except (smtplib.SMTPException, OSError) as exc:
            raise ProviderError(str(exc)) from exc
        return str(email["Message-ID"])

    async def adeliver(self, message: OutgoingEmail) -> str:
        import aiosmtplib

        user, password = self._credentials()
        email = self.build_message(message)
        try:
            await release_db_connection()
            await aiosmtplib.send(
                email,
                hostname=SMTP_HOST,
                port=SMTP_PORT,
                username=user,
                password=password,
                use_tls=True,
                timeout=TIMEOUT_SECONDS,
            )
        except (aiosmtplib.SMTPException, OSError) as exc:
            raise ProviderError(str(exc)) from exc
        return str(email["Message-ID"])

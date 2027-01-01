"""Sends email through Gmail's SMTP server."""

from django.conf import settings

from apps.notifications.messaging.email.handlers.smtp_sender import (
    SmtpSender,
    SmtpServer,
)
from apps.notifications.messaging.exceptions import ProviderNotConfiguredError


class GmailSender(SmtpSender):
    """Gmail with an app password: SMTP preset to smtp.gmail.com over SSL."""

    name = "gmail"

    def server(self) -> SmtpServer:
        user = settings.DEFAULT_FROM_EMAIL
        password = settings.EMAIL_PASSWORD
        if not user or not password:
            raise ProviderNotConfiguredError("EMAIL_PASSWORD is not set.")

        return SmtpServer(
            host="smtp.gmail.com",
            port=465,
            security="ssl",
            user=user,
            password=password,
        )

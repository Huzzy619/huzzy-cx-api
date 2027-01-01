"""Picks the email provider from the settings."""

from django.conf import settings

from apps.notifications.messaging.email.handlers.base_sender import BaseEmailSender
from apps.notifications.messaging.email.handlers.console_sender import (
    ConsoleEmailSender,
)
from apps.notifications.messaging.email.handlers.gmail_sender import GmailSender
from apps.notifications.messaging.email.handlers.mailersend_sender import MailerSender
from apps.notifications.messaging.email.handlers.resend_sender import ResendSender
from apps.notifications.messaging.email.handlers.smtp_sender import SmtpSender
from apps.notifications.messaging.email.handlers.zepto_sender import ZeptoSender


class EmailSenderFactory:
    @staticmethod
    def get_email_provider(provider: str | None = None) -> BaseEmailSender:
        provider = (provider or settings.EMAIL_PROVIDER or "console").lower()
        match provider:
            case "zepto":
                return ZeptoSender()
            case "mailersend":
                return MailerSender()
            case "gmail":
                return GmailSender()
            case "smtp":
                return SmtpSender()
            case "resend":
                return ResendSender()
            case "console":
                return ConsoleEmailSender()
            case _:
                raise NotImplementedError(f"Unknown email provider: {provider}")

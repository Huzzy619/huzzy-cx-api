"""Sends email through the Resend API."""

from django.conf import settings

from apps.notifications.messaging.email.handlers.base_sender import (
    HttpEmailSender,
    OutgoingEmail,
)
from apps.notifications.messaging.exceptions import ProviderNotConfiguredError
from apps.notifications.messaging.http import provider_url


class ResendSender(HttpEmailSender):
    name = "resend"
    API_URL = "https://api.resend.com/emails"

    def build_request(self, message: OutgoingEmail) -> tuple[str, dict, dict]:
        api_key = str(getattr(settings, "RESEND_API_KEY", "") or "")
        if not api_key:
            raise ProviderNotConfiguredError("RESEND_API_KEY is not set.")

        body = {
            "from": f"{message.from_name} <{message.from_email}>",
            "to": message.recipient_list,
            "subject": message.subject,
            "html": message.html,
            "text": message.text,
        }

        if message.reply_to_email:
            body["reply_to"] = message.reply_to_email

        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }

        if message.client_reference:
            headers["Idempotency-Key"] = message.client_reference

        return provider_url("RESEND_API_URL", self.API_URL), headers, body

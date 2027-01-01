"""Sends email through the MailerSend API."""

import logging
import re

import httpx
from django.conf import settings

from apps.notifications.messaging.email.handlers.base_sender import (
    HttpEmailSender,
    OutgoingEmail,
)
from apps.notifications.messaging.exceptions import ProviderNotConfiguredError
from apps.notifications.messaging.http import provider_url

logger = logging.getLogger(__name__)


class MailerSender(HttpEmailSender):
    name = "mailersend"
    API_URL = "https://api.mailersend.com/v1/email"

    def build_request(self, message: OutgoingEmail) -> tuple[str, dict, dict]:
        api_key = str(getattr(settings, "MAILERSEND_API_KEY", "") or "")
        if not api_key:
            raise ProviderNotConfiguredError("MAILERSEND_API_KEY is not set.")

        body = {
            "from": {"email": message.from_email, "name": message.from_name},
            "to": [{"email": recipient} for recipient in message.recipient_list],
            "subject": message.subject,
            "html": message.html,
            "text": message.text,
        }

        if message.reply_to_email:
            body["reply_to"] = {
                "email": message.reply_to_email,
                "name": message.reply_to_name or message.from_name,
            }

        logger.info(
            "MailerSend request prepared recipient_count=%s has_html=%s has_text=%s",
            len(message.recipient_list),
            bool(message.html),
            bool(message.text),
        )

        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }

        return provider_url("MAILERSEND_API_URL", self.API_URL), headers, body

    def message_id(self, response: httpx.Response) -> str:
        return response.headers.get("x-message-id", "")

    def check(self, response: httpx.Response) -> str:
        if response.status_code >= 400:
            # Validation responses are useful for debugging; mask email addresses
            # in case the provider echoes request data in its error message.
            detail = re.sub(
                r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@"
                r"[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?",
                "[redacted-email]",
                response.text[:4000],
            )
            logger.error(
                "MailerSend rejected email status=%s response=%s",
                response.status_code,
                detail,
            )

        return super().check(response)

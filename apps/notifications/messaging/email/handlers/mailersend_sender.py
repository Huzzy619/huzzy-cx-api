from __future__ import annotations

import httpx
from django.conf import settings

from apps.notifications.messaging.email.handlers.base_sender import (
    HttpEmailSender,
    OutgoingEmail,
)
from apps.notifications.messaging.exceptions import ProviderNotConfiguredError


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
            "reply_to": {
                "email": message.reply_to_email or message.from_email,
                "name": message.reply_to_name or message.from_name,
            },
        }
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "X-Requested-With": "XMLHttpRequest",
        }
        return self.API_URL, headers, body

    def message_id(self, response: httpx.Response) -> str:
        return response.headers.get("x-message-id", "")

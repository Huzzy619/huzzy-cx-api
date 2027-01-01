"""Sends email through the ZeptoMail API."""

from django.conf import settings

from apps.notifications.messaging.email.handlers.base_sender import (
    HttpEmailSender,
    OutgoingEmail,
)
from apps.notifications.messaging.exceptions import ProviderNotConfiguredError
from apps.notifications.messaging.http import provider_url


class ZeptoSender(HttpEmailSender):
    name = "zepto"
    API_URL = "https://api.zeptomail.com/v1.1/email"

    def build_request(self, message: OutgoingEmail) -> tuple[str, dict, dict]:
        api_key = str(getattr(settings, "ZEPTO_API_KEY", "") or "")
        if not api_key:
            raise ProviderNotConfiguredError("ZEPTO_API_KEY is not set.")

        mail_from = {"name": message.from_name, "address": message.from_email}
        body = {
            "from": mail_from,
            "to": [
                {"email_address": {"address": recipient}}
                for recipient in message.recipient_list
            ],
            "reply_to": [
                {
                    "address": message.reply_to_email or mail_from["address"],
                    "name": message.reply_to_name or mail_from["name"],
                }
            ],
            "subject": message.subject,
            "htmlbody": message.html,
            "textbody": message.text,
            "track_clicks": False,
            "track_opens": True,
        }

        if message.client_reference:
            body["client_reference"] = message.client_reference

        headers = {
            "accept": "application/json",
            "content-type": "application/json",
            "authorization": f"Zoho-enczapikey {api_key}",
        }

        return provider_url("ZEPTO_API_URL", self.API_URL), headers, body

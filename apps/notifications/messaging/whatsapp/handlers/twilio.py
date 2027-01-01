"""Sends WhatsApp notifications through Twilio."""

from django.conf import settings

from apps.notifications.messaging.exceptions import ProviderNotConfiguredError
from apps.notifications.messaging.http import apost, json_id, post
from apps.notifications.messaging.phone_guard import guard_recipient
from apps.notifications.messaging.sms.handlers.twilio import twilio_request


class TwilioWhatsAppSender:
    name = "twilio"

    def _request(self, message: str, to: str):
        number = str(getattr(settings, "TWILIO_WHATSAPP_NUMBER", "") or "")
        if not number:
            raise ProviderNotConfiguredError("TWILIO_WHATSAPP_NUMBER is not set.")

        return twilio_request(
            to=f"whatsapp:{to}", body=message, sender=f"whatsapp:{number}"
        )

    def send_message(self, message: str, to: str) -> str:
        guard_recipient(to)
        url, form, auth = self._request(message, to)
        return json_id(post(self.name, url, data=form, auth=auth), "sid")

    async def asend_message(self, message: str, to: str) -> str:
        guard_recipient(to)
        url, form, auth = self._request(message, to)
        return json_id(await apost(self.name, url, data=form, auth=auth), "sid")

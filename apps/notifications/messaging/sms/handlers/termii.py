"""Sends SMS through Termii."""

from django.conf import settings

from apps.notifications.messaging.exceptions import ProviderNotConfiguredError
from apps.notifications.messaging.http import apost, json_id, post, provider_url
from apps.notifications.messaging.phone_guard import guard_recipient
from apps.notifications.messaging.sms.handlers.base_sender import BaseSMSSender


class TermiiSMS(BaseSMSSender):
    name = "termii"
    API_URL = "https://api.ng.termii.com/api/sms/send"

    def _payload(self, to: str, text: str) -> dict:
        api_key = str(getattr(settings, "TERMII_API_KEY", "") or "")
        if not api_key:
            raise ProviderNotConfiguredError("TERMII_API_KEY is not set.")

        return {
            "api_key": api_key,
            "to": to,
            "from": str(getattr(settings, "TERMII_SENDER", "") or "Kora"),
            "sms": text,
            "type": "plain",
            "channel": "generic",
        }

    def send_sms(self, *, to: str, text: str) -> str:
        guard_recipient(to)

        response = post(
            self.name,
            provider_url("TERMII_API_URL", self.API_URL),
            json=self._payload(to, text),
        )
        return json_id(response, "message_id", "id")

    async def send_sms_async(self, *, to: str, text: str) -> str:
        guard_recipient(to)

        response = await apost(
            self.name,
            provider_url("TERMII_API_URL", self.API_URL),
            json=self._payload(to, text),
        )
        return json_id(response, "message_id", "id")

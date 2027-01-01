"""Sends SMS through Twilio."""

from django.conf import settings

from apps.notifications.messaging.exceptions import ProviderNotConfiguredError
from apps.notifications.messaging.http import apost, json_id, post
from apps.notifications.messaging.phone_guard import guard_recipient
from apps.notifications.messaging.sms.handlers.base_sender import BaseSMSSender


def twilio_request(
    *, to: str, body: str, sender: str
) -> tuple[str, dict, tuple[str, str]]:
    sid = str(getattr(settings, "TWILIO_ACCOUNT_SID", "") or "")
    token = str(getattr(settings, "TWILIO_AUTH_TOKEN", "") or "")
    if not sid or not token:
        raise ProviderNotConfiguredError("Twilio credentials are not set.")

    url = f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json"
    return url, {"To": to, "From": sender, "Body": body}, (sid, token)


class TwilioSMS(BaseSMSSender):
    name = "twilio"

    def _request(self, to: str, text: str):
        sender = str(getattr(settings, "TWILIO_FROM", "") or "")
        return twilio_request(to=to, body=text, sender=sender)

    def send_sms(self, *, to: str, text: str) -> str:
        guard_recipient(to)
        url, form, auth = self._request(to, text)
        return json_id(post(self.name, url, data=form, auth=auth), "sid")

    async def send_sms_async(self, *, to: str, text: str) -> str:
        guard_recipient(to)
        url, form, auth = self._request(to, text)
        return json_id(await apost(self.name, url, data=form, auth=auth), "sid")

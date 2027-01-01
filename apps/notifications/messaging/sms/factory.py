"""Picks the SMS provider from the settings."""

from django.conf import settings

from apps.notifications.messaging.sms.handlers.base_sender import BaseSMSSender
from apps.notifications.messaging.sms.handlers.console import ConsoleSMS
from apps.notifications.messaging.sms.handlers.termii import TermiiSMS
from apps.notifications.messaging.sms.handlers.twilio import TwilioSMS


def _auto() -> str:
    if getattr(settings, "TERMII_API_KEY", ""):
        return "termii"

    if getattr(settings, "TWILIO_ACCOUNT_SID", "") and getattr(
        settings, "TWILIO_AUTH_TOKEN", ""
    ):
        return "twilio"

    return "console"


class SMSProviderFactory:
    @staticmethod
    def get_sms_provider(provider: str | None = None) -> BaseSMSSender:
        provider = (provider or getattr(settings, "SMS_PROVIDER", "") or "auto").lower()
        if provider == "auto":
            provider = _auto()

        match provider:
            case "termii":
                return TermiiSMS()
            case "twilio":
                return TwilioSMS()
            case "console":
                return ConsoleSMS()
            case _:
                raise NotImplementedError(f"Unknown SMS provider: {provider}")

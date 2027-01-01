"""Picks the WhatsApp provider for notifications from the settings."""

from django.conf import settings

from apps.notifications.messaging.whatsapp.handlers.console import ConsoleWhatsAppSender
from apps.notifications.messaging.whatsapp.handlers.twilio import TwilioWhatsAppSender


class WhatsAppSenderFactory:
    @staticmethod
    def get_whatsapp_provider(provider: str | None = None):
        provider = (
            provider or getattr(settings, "WHATSAPP_PROVIDER", "") or "auto"
        ).lower()
        if provider == "auto":
            provider = (
                "twilio"
                if getattr(settings, "TWILIO_WHATSAPP_NUMBER", "")
                else "console"
            )

        match provider:
            case "twilio":
                return TwilioWhatsAppSender()
            case "console":
                return ConsoleWhatsAppSender()
            case _:
                raise NotImplementedError(f"Unknown WhatsApp provider: {provider}")

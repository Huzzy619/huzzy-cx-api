"""Provider registry.

The adapter is selected from configuration, never from untrusted request input.
The webhook path passes the provider slug from the URL, which is matched
against the adapters supported by this deployment; an unknown slug is a 404 at
the API layer.
"""

from django.conf import settings

from apps.telephony.ports import TelephonyAdapter

# Twilio numbers reach the platform through LiveKit SIP.
_SUPPORTED = {"livekit", "livekit-cloud", "twilio"}


def get_telephony_adapter(provider: str | None = None) -> TelephonyAdapter:
    slug = provider or settings.TELEPHONY_PROVIDER
    if slug in {"livekit", "twilio"}:
        from apps.telephony.providers.livekit import (
            LiveKitTelephonyAdapter,
        )  # noqa: PLC0415

        return LiveKitTelephonyAdapter.from_settings()

    if slug == "livekit-cloud":
        from apps.telephony.providers.livekit import (
            LiveKitTelephonyAdapter,
        )  # noqa: PLC0415

        return LiveKitTelephonyAdapter(
            api_key=getattr(settings, "LIVEKIT_CLOUD_API_KEY", "") or "",
            api_secret=getattr(settings, "LIVEKIT_CLOUD_API_SECRET", "") or "",
        )

    raise RuntimeError(f"Unsupported TELEPHONY_PROVIDER: {slug!r}")


def is_supported_provider(provider: str) -> bool:
    return provider in _SUPPORTED

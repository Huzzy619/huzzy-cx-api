"""Platform + org capability map for telephony / LiveKit dual-plane features.

Tenants see booleans only — never LiveKit Cloud credential names.
"""

from __future__ import annotations

from django.conf import settings

from apps.billing.services.credits import cloud_simulations_platform_enabled
from apps.organisations.models import Organisation
from apps.telephony.services.livekit_control import (
    livekit_sip_uri,
    whatsapp_connector_configured,
)


def sip_pstn_platform_enabled() -> bool:
    url = (getattr(settings, "LIVEKIT_URL", "") or "").strip()
    return bool(url and livekit_sip_uri())


def whatsapp_voice_platform_enabled() -> bool:
    return bool(
        getattr(settings, "WHATSAPP_VOICE_PLATFORM_ENABLED", True)
    ) and whatsapp_connector_configured()


def whatsapp_voice_settings_for(organisation: Organisation) -> dict:
    meta = organisation.metadata if isinstance(organisation.metadata, dict) else {}
    raw = meta.get("whatsapp_voice")
    wa = raw if isinstance(raw, dict) else {}
    platform = whatsapp_voice_platform_enabled()
    org_flag = bool(wa.get("enabled", False))
    return {
        "enabled": platform and org_flag,
        "org_flag": org_flag,
        "platform_enabled": platform,
        "credits_per_call": int(
            wa.get("credits_per_call")
            or getattr(settings, "WHATSAPP_VOICE_CREDITS_PER_CALL", 40)
        ),
    }


def telephony_capabilities(*, organisation: Organisation | None = None) -> dict:
    sip_ok = sip_pstn_platform_enabled()
    wa_platform = whatsapp_voice_platform_enabled()
    wa_org = False
    wa_credits = int(getattr(settings, "WHATSAPP_VOICE_CREDITS_PER_CALL", 40))
    if organisation is not None:
        wa = whatsapp_voice_settings_for(organisation)
        wa_org = wa["enabled"]
        wa_credits = wa["credits_per_call"]

    cloud_sims_platform = cloud_simulations_platform_enabled()
    cloud_sims_org = False
    if organisation is not None:
        from apps.billing.services.credits import cloud_settings_for

        cloud_sims_org = cloud_settings_for(organisation)["enabled"]

    return {
        "sip_pstn": sip_ok,
        "sip_uri": livekit_sip_uri() if sip_ok else "",
        "whatsapp_voice": wa_org if organisation is not None else wa_platform,
        "whatsapp_voice_platform": wa_platform,
        "whatsapp_voice_credits_per_call": wa_credits,
        "cloud_simulations": cloud_sims_org
        if organisation is not None
        else cloud_sims_platform,
        "cloud_worker_required": wa_platform,
    }

"""Telephony capability map."""

from __future__ import annotations

import pytest
from django.test import override_settings

from apps.telephony.services.capabilities import (
    sip_pstn_platform_enabled,
    telephony_capabilities,
    whatsapp_voice_platform_enabled,
    whatsapp_voice_settings_for,
)

pytestmark = pytest.mark.unit


@override_settings(
    LIVEKIT_URL="ws://livekit:7880",
    LIVEKIT_SIP_URI="sip:example.com:5060;transport=tcp",
)
def test_sip_pstn_enabled_when_url_and_sip_uri_set():
    assert sip_pstn_platform_enabled() is True


@override_settings(LIVEKIT_URL="", LIVEKIT_SIP_URI="")
def test_sip_pstn_disabled_without_config():
    assert sip_pstn_platform_enabled() is False


@override_settings(
    WHATSAPP_VOICE_PLATFORM_ENABLED=True,
    LIVEKIT_CLOUD_PROJECT_URL="wss://proj.livekit.cloud",
    LIVEKIT_CLOUD_API_KEY="key",
    LIVEKIT_CLOUD_API_SECRET="secret",
)
def test_whatsapp_platform_requires_cloud_creds():
    assert whatsapp_voice_platform_enabled() is True


@override_settings(
    WHATSAPP_VOICE_PLATFORM_ENABLED=True,
    LIVEKIT_CLOUD_PROJECT_URL="",
    LIVEKIT_CLOUD_API_KEY="",
    LIVEKIT_CLOUD_API_SECRET="",
)
def test_whatsapp_platform_off_without_cloud():
    assert whatsapp_voice_platform_enabled() is False


@override_settings(
    WHATSAPP_VOICE_PLATFORM_ENABLED=True,
    LIVEKIT_CLOUD_PROJECT_URL="wss://proj.livekit.cloud",
    LIVEKIT_CLOUD_API_KEY="key",
    LIVEKIT_CLOUD_API_SECRET="secret",
    WHATSAPP_VOICE_CREDITS_PER_CALL=40,
)
def test_whatsapp_org_gate(db, organisation):
    organisation.metadata = {}
    organisation.save(update_fields=["metadata"])
    settings = whatsapp_voice_settings_for(organisation)
    assert settings["platform_enabled"] is True
    assert settings["enabled"] is False

    organisation.metadata = {"whatsapp_voice": {"enabled": True}}
    organisation.save(update_fields=["metadata"])
    settings = whatsapp_voice_settings_for(organisation)
    assert settings["enabled"] is True
    assert settings["credits_per_call"] == 40


@override_settings(
    LIVEKIT_URL="ws://x",
    LIVEKIT_SIP_URI="sip:x:5060;transport=tcp",
    LIVEKIT_CLOUD_PROJECT_URL="wss://proj.livekit.cloud",
    LIVEKIT_CLOUD_API_KEY="key",
    LIVEKIT_CLOUD_API_SECRET="secret",
    WHATSAPP_VOICE_PLATFORM_ENABLED=True,
)
def test_telephony_capabilities_no_secret_leak(db, organisation):
    organisation.metadata = {"whatsapp_voice": {"enabled": True}}
    organisation.save(update_fields=["metadata"])
    caps = telephony_capabilities(organisation=organisation)
    blob = str(caps)
    assert "LIVEKIT_CLOUD" not in blob
    assert "API_SECRET" not in blob
    assert caps["whatsapp_voice"] is True
    assert caps["sip_pstn"] is True

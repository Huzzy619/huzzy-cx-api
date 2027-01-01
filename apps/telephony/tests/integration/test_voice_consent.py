"""Unsigned webhooks are refused and nothing is recorded unless asked."""

import hashlib
import hmac
from unittest.mock import AsyncMock, patch

import pytest

from apps.common.exceptions import KoraError
from apps.telephony.services.livekit.control import LiveKitControl
from apps.telephony.services.livekit.recording import (
    recording_enabled,
    start_session_recording,
)
from apps.telephony.services.whatsapp import _verify_signature
from apps.voice_agents.models import VoiceSession
from testkit import factories

pytestmark = [pytest.mark.integration, pytest.mark.django_db(transaction=True)]

BODY = b'{"entry": []}'


def _signed(secret):
    digest = hmac.new(secret.encode(), BODY, hashlib.sha256).hexdigest()
    return {"x-hub-signature-256": f"sha256={digest}"}


@pytest.mark.parametrize("headers", [{}, _signed(""), _signed("guess")])
def test_whatsapp_webhook_is_refused_without_an_app_secret(settings, headers):
    settings.META_APP_SECRET = ""
    with pytest.raises(KoraError):
        _verify_signature(headers=headers, body=BODY)


@pytest.mark.parametrize("headers", [{}, _signed("wrong")])
def test_whatsapp_webhook_with_a_bad_signature_is_refused(settings, headers):
    settings.META_APP_SECRET = "app-secret"
    with pytest.raises(KoraError):
        _verify_signature(headers=headers, body=BODY)


def test_correctly_signed_whatsapp_webhook_is_accepted(settings):
    settings.META_APP_SECRET = "app-secret"
    _verify_signature(headers=_signed("app-secret"), body=BODY)


@pytest.mark.parametrize(
    ("config", "simulation", "enabled"),
    [
        ({}, False, False),
        ({}, True, False),
        ({"recording_disclosure": "Recorded."}, False, False),
        ({"read_recording_disclosure": True}, False, False),
        ({"recording_required": True}, False, True),
        (
            {"recording_disclosure": "Recorded.", "read_recording_disclosure": True},
            False,
            True,
        ),
        # A test-call setting must never record real callers.
        ({"simulation_recording": True}, False, False),
        ({"simulation_recording": True}, True, True),
        ({"recording_required": True}, True, True),
    ],
)
def test_recording_is_off_unless_enabled(config, simulation, enabled):
    assert recording_enabled(config, is_simulation=simulation) is enabled


@pytest.mark.parametrize(
    ("config", "started"), [({}, False), ({"recording_required": True}, True)]
)
async def test_the_platform_enforces_the_policy_when_asked_to_record(
    settings, config, started
):
    settings.LIVEKIT_URL = "ws://livekit:7880"
    settings.LIVEKIT_API_KEY = "devkey"
    settings.LIVEKIT_API_SECRET = "secret_dev_key_koracx_32chars_min"
    settings.AWS_S3_ENDPOINT_URL = "http://minio:9000"
    version = await factories.VoiceAgentVersionFactory.create(config=config)
    session = await factories.VoiceSessionFactory.create(
        organisation=await _organisation_of(version),
        voice_agent_version=version,
        status=VoiceSession.Status.ACTIVE,
    )

    with patch.object(
        LiveKitControl, "start_audio_egress", new_callable=AsyncMock, return_value="E"
    ) as egress:
        result = await start_session_recording(session)

    assert result["started"] is started
    assert egress.await_count == int(started)

    if not started:
        assert result["error"] == "recording_not_enabled"


async def _organisation_of(version):
    from apps.voice_agents.models import VoiceAgentVersion

    row = await VoiceAgentVersion.objects.select_related(
        "voice_agent__organisation"
    ).aget(pk=version.pk)
    return row.voice_agent.organisation

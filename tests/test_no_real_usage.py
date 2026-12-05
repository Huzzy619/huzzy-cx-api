"""The suite must not place calls or reach a third party."""

import os
import socket

import pytest
from django.conf import settings


@pytest.mark.parametrize(
    "name",
    [
        "LIVEKIT_URL",
        "LIVEKIT_API_KEY",
        "LIVEKIT_API_SECRET",
        "LIVEKIT_SIP_URI",
        "LIVEKIT_CLOUD_PROJECT_URL",
        "LIVEKIT_CLOUD_API_KEY",
        "LIVEKIT_CLOUD_API_SECRET",
        "POSTHOG_API_KEY",
        "EMBEDDING_API_KEY",
        "MILVUS_URI",
    ],
)
def test_external_settings_are_blank(name):
    assert getattr(settings, name) == ""


def test_provider_keys_are_not_in_the_process_environment():
    # SDKs read these directly, past Django settings.
    leaked = [
        name
        for name in os.environ
        if name.startswith("LIVEKIT_")
        or name in {"OPENAI_API_KEY", "DEEPGRAM_API_KEY", "CARTESIA_API_KEY"}
    ]
    assert leaked == []


def test_temporal_points_nowhere():
    assert settings.TEMPORAL_ADDRESS.split(":")[0].endswith(".invalid")


def test_outbound_connections_are_refused():
    with socket.socket() as sock, pytest.raises(OSError, match="blocked in tests"):
        sock.settimeout(1)
        sock.connect(("203.0.113.1", 443))

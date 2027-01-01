"""Object storage signs with the configured region and addressing style."""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from apps.interactions.services.transcripts.artifacts import _object_exists, _s3_client

pytestmark = pytest.mark.unit


def _storage(settings, **overrides):
    settings.AWS_S3_ENDPOINT_URL = "https://storage.example"
    settings.AWS_S3_PUBLIC_ENDPOINT_URL = ""
    settings.AWS_ACCESS_KEY_ID = "key"
    settings.AWS_SECRET_ACCESS_KEY = "secret"
    settings.AWS_S3_REGION_NAME = "us-east-1"
    settings.AWS_S3_ADDRESSING_STYLE = "path"
    for name, value in overrides.items():
        setattr(settings, name, value)


def test_client_uses_configured_region_and_virtual_addressing(settings):
    _storage(
        settings, AWS_S3_REGION_NAME="eu-central-1", AWS_S3_ADDRESSING_STYLE="virtual"
    )
    client = _s3_client()
    assert client.meta.region_name == "eu-central-1"
    assert client.meta.config.s3["addressing_style"] == "virtual"


def test_client_defaults_to_path_style_for_minio(settings):
    _storage(settings)
    assert _s3_client().meta.config.s3["addressing_style"] == "path"


def test_missing_credentials_never_marks_a_recording_available(settings):
    _storage(settings, AWS_ACCESS_KEY_ID="")
    assert _object_exists("recordings/x.ogg") is False


def test_egress_upload_signs_with_the_same_region(settings):
    from apps.telephony.services.livekit.control import LiveKitControl

    _storage(
        settings,
        AWS_S3_REGION_NAME="eu-central-1",
        AWS_S3_ADDRESSING_STYLE="virtual",
        RECORDINGS_BUCKET="calls",
    )

    lk = MagicMock()
    lk.egress.start_room_composite_egress = AsyncMock(
        return_value=MagicMock(egress_id="EG_1")
    )
    api = MagicMock()
    api.__aenter__ = AsyncMock(return_value=lk)
    api.__aexit__ = AsyncMock(return_value=None)
    control = LiveKitControl(url="wss://lk", api_key="k", api_secret="s")

    with patch("apps.telephony.services.livekit.control._api", return_value=api):
        egress_id = asyncio.run(
            control.start_audio_egress(
                room_name="call-1",
                interaction_id="abc",
                s3_endpoint="https://storage.example",
            )
        )

    assert egress_id == "EG_1"
    request = lk.egress.start_room_composite_egress.await_args.args[0]
    upload = request.file_outputs[0].s3
    assert upload.region == "eu-central-1"
    assert upload.force_path_style is False
    assert upload.bucket == "calls"
    assert request.file_outputs[0].filepath == "recordings/abc.ogg"

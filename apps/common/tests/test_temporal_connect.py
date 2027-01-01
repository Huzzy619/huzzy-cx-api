"""Temporal connections are built from settings, so Cloud is an env change."""

import asyncio
from unittest.mock import AsyncMock, patch

import pytest
from temporalio.service import TLSConfig

from apps.common.temporal import connect_temporal, temporal_connect_kwargs

pytestmark = pytest.mark.unit

SELF_HOSTED = {
    "TEMPORAL_ADDRESS": "temporal:7233",
    "TEMPORAL_NAMESPACE": "default",
    "TEMPORAL_API_KEY": "",
    "TEMPORAL_TLS": None,
    "TEMPORAL_TLS_CLIENT_CERT": "",
    "TEMPORAL_TLS_CLIENT_KEY": "",
    "TEMPORAL_TLS_SERVER_ROOT_CA": "",
    "TEMPORAL_TLS_DOMAIN": "",
}


def test_self_hosted_connects_without_tls_or_key(settings):
    for key, value in SELF_HOSTED.items():
        setattr(settings, key, value)
    assert temporal_connect_kwargs() == {
        "namespace": "default",
        "api_key": None,
        "tls": False,
    }


def test_cloud_api_key_turns_tls_on(settings):
    for key, value in SELF_HOSTED.items():
        setattr(settings, key, value)

    settings.TEMPORAL_ADDRESS = "ns.acct.tmprl.cloud:7233"
    settings.TEMPORAL_NAMESPACE = "ns.acct"
    settings.TEMPORAL_API_KEY = "secret"

    with patch("temporalio.client.Client.connect", new=AsyncMock()) as connect:
        asyncio.run(connect_temporal())

    connect.assert_awaited_once_with(
        "ns.acct.tmprl.cloud:7233", namespace="ns.acct", api_key="secret", tls=True
    )


def test_mtls_certificate_files_build_a_tls_config(settings, tmp_path):
    for key, value in SELF_HOSTED.items():
        setattr(settings, key, value)

    cert = tmp_path / "client.pem"
    key = tmp_path / "client.key"
    cert.write_bytes(b"cert")
    key.write_bytes(b"key")
    settings.TEMPORAL_TLS_CLIENT_CERT = str(cert)
    settings.TEMPORAL_TLS_CLIENT_KEY = str(key)

    tls = temporal_connect_kwargs()["tls"]

    assert isinstance(tls, TLSConfig)
    assert tls.client_cert == b"cert"
    assert tls.client_private_key == b"key"

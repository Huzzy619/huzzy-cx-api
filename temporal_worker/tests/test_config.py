import asyncio
from unittest.mock import AsyncMock, patch

import pytest
from temporalio.service import TLSConfig

from temporal_worker.config import connect_temporal, load_config, temporal_tls

TEMPORAL_KEYS = [
    "TEMPORAL_ADDRESS",
    "TEMPORAL_NAMESPACE",
    "TEMPORAL_API_KEY",
    "TEMPORAL_TLS",
    "TEMPORAL_TLS_CLIENT_CERT",
    "TEMPORAL_TLS_CLIENT_KEY",
    "TEMPORAL_TLS_SERVER_ROOT_CA",
    "TEMPORAL_TLS_DOMAIN",
]


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for key in TEMPORAL_KEYS:
        monkeypatch.delenv(key, raising=False)


def test_self_hosted_has_no_tls():
    config = load_config()
    assert config.temporal_address == "localhost:7233"
    assert temporal_tls(config) is False


def test_api_key_turns_tls_on(monkeypatch):
    monkeypatch.setenv("TEMPORAL_API_KEY", "secret")
    assert temporal_tls(load_config()) is True


def test_tls_can_be_forced_off(monkeypatch):
    monkeypatch.setenv("TEMPORAL_API_KEY", "secret")
    monkeypatch.setenv("TEMPORAL_TLS", "false")
    assert temporal_tls(load_config()) is False


def test_mtls_reads_inline_pem(monkeypatch):
    pem = "-----BEGIN CERTIFICATE-----\nabc\n-----END CERTIFICATE-----"
    monkeypatch.setenv("TEMPORAL_TLS_CLIENT_CERT", pem)
    monkeypatch.setenv("TEMPORAL_TLS_CLIENT_KEY", pem)
    tls = temporal_tls(load_config())
    assert isinstance(tls, TLSConfig)
    assert tls.client_cert == pem.encode()


def test_connect_passes_cloud_credentials(monkeypatch):
    monkeypatch.setenv("TEMPORAL_ADDRESS", "ns.acct.tmprl.cloud:7233")
    monkeypatch.setenv("TEMPORAL_NAMESPACE", "ns.acct")
    monkeypatch.setenv("TEMPORAL_API_KEY", "secret")

    with patch("temporal_worker.config.Client.connect", new=AsyncMock()) as connect:
        asyncio.run(connect_temporal())

    connect.assert_awaited_once_with(
        "ns.acct.tmprl.cloud:7233", namespace="ns.acct", api_key="secret", tls=True
    )

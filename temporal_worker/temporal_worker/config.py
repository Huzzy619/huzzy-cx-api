"""Worker settings, read from the environment in one place.

The worker ships as its own image, so it cannot import the API's Django
settings. The Temporal keys mirror the API's (see ``config/settings/base.py``)
so the same env file configures both. Values are read on each call so tests
can change them with ``monkeypatch.setenv``.
"""

import os
from dataclasses import dataclass
from pathlib import Path

from temporalio.client import Client
from temporalio.service import TLSConfig


@dataclass(frozen=True)
class WorkerConfig:
    temporal_address: str
    temporal_namespace: str
    temporal_task_queue: str
    temporal_api_key: str
    temporal_tls: bool | None
    temporal_tls_client_cert: str
    temporal_tls_client_key: str
    temporal_tls_server_root_ca: str
    temporal_tls_domain: str
    kora_api_base_url: str
    worker_token: str


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


def _optional_bool(name: str) -> bool | None:
    value = _env(name).strip().lower()
    if not value:
        return None

    return value in {"1", "true", "yes", "on"}


def load_config() -> WorkerConfig:
    return WorkerConfig(
        temporal_address=_env("TEMPORAL_ADDRESS", "localhost:7233"),
        temporal_namespace=_env("TEMPORAL_NAMESPACE", "default"),
        temporal_task_queue=_env("TEMPORAL_TASK_QUEUE", "kora.health"),
        temporal_api_key=_env("TEMPORAL_API_KEY"),
        temporal_tls=_optional_bool("TEMPORAL_TLS"),
        temporal_tls_client_cert=_env("TEMPORAL_TLS_CLIENT_CERT"),
        temporal_tls_client_key=_env("TEMPORAL_TLS_CLIENT_KEY"),
        temporal_tls_server_root_ca=_env("TEMPORAL_TLS_SERVER_ROOT_CA"),
        temporal_tls_domain=_env("TEMPORAL_TLS_DOMAIN"),
        kora_api_base_url=_env("KORA_API_BASE_URL", "http://localhost:8000/api/v1"),
        worker_token=_env("TEMPORAL_WORKER_TOKEN"),
    )


def _pem(value: str) -> bytes | None:
    """Accept either inline PEM text or a path to a PEM file."""

    if not value:
        return None
    if value.lstrip().startswith("-----BEGIN"):
        return value.encode()

    return Path(value).read_bytes()


def temporal_tls(config: WorkerConfig) -> bool | TLSConfig:
    """TLS for ``Client.connect``; on by default when credentials are set."""

    wants_tls = config.temporal_tls
    if wants_tls is None:
        wants_tls = bool(config.temporal_api_key or config.temporal_tls_client_cert)
    if not wants_tls:
        return False

    has_tls_files = (
        config.temporal_tls_client_cert
        or config.temporal_tls_server_root_ca
        or config.temporal_tls_domain
    )
    if not has_tls_files:
        return True

    return TLSConfig(
        client_cert=_pem(config.temporal_tls_client_cert),
        client_private_key=_pem(config.temporal_tls_client_key),
        server_root_ca_cert=_pem(config.temporal_tls_server_root_ca),
        domain=config.temporal_tls_domain or None,
    )


async def connect_temporal(config: WorkerConfig | None = None) -> Client:
    config = config or load_config()
    return await Client.connect(
        config.temporal_address,
        namespace=config.temporal_namespace,
        api_key=config.temporal_api_key or None,
        tls=temporal_tls(config),
    )

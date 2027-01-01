"""Connect to Temporal using settings only.

Self-hosted Temporal needs just an address and namespace. Temporal Cloud also
needs TLS plus either an API key or an mTLS client certificate. Every caller
goes through ``connect_temporal`` so switching between them is an env change.
"""

from pathlib import Path
from typing import Any

from django.conf import settings


def _pem(value: str) -> bytes | None:
    """Accept either inline PEM text or a path to a PEM file."""

    if not value:
        return None
    if value.lstrip().startswith("-----BEGIN"):
        return value.encode()

    return Path(value).read_bytes()


def temporal_tls(
    *,
    tls: bool | None,
    api_key: str,
    client_cert: str,
    client_key: str,
    server_root_ca: str,
    domain: str,
) -> Any:
    """Return the ``tls`` argument for ``Client.connect``.

    ``tls=None`` means "decide for me": on when an API key or client
    certificate is configured, off otherwise (local dev server).
    """

    from temporalio.service import TLSConfig

    wants_tls = tls if tls is not None else bool(api_key or client_cert)
    if not wants_tls:
        return False
    if not (client_cert or server_root_ca or domain):
        return True

    return TLSConfig(
        client_cert=_pem(client_cert),
        client_private_key=_pem(client_key),
        server_root_ca_cert=_pem(server_root_ca),
        domain=domain or None,
    )


def temporal_connect_kwargs() -> dict[str, Any]:
    api_key = settings.TEMPORAL_API_KEY
    return {
        "namespace": settings.TEMPORAL_NAMESPACE,
        "api_key": api_key or None,
        "tls": temporal_tls(
            tls=settings.TEMPORAL_TLS,
            api_key=api_key,
            client_cert=settings.TEMPORAL_TLS_CLIENT_CERT,
            client_key=settings.TEMPORAL_TLS_CLIENT_KEY,
            server_root_ca=settings.TEMPORAL_TLS_SERVER_ROOT_CA,
            domain=settings.TEMPORAL_TLS_DOMAIN,
        ),
    }


async def connect_temporal():
    """Open a Temporal client for the configured address and credentials."""

    from temporalio.client import Client

    return await Client.connect(settings.TEMPORAL_ADDRESS, **temporal_connect_kwargs())

"""Non-blocking HTTP to the Kora control plane.

Activities are ``async def`` and share the worker's event loop, so a blocking
``httpx.post`` would stall every other activity and heartbeat. One pooled
``httpx.AsyncClient`` is kept per event loop (tests run several loops).
"""

from __future__ import annotations

import asyncio
import os
import weakref

import httpx

_clients: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, httpx.AsyncClient] = (
    weakref.WeakKeyDictionary()
)


def _make_client() -> httpx.AsyncClient:
    return httpx.AsyncClient()


def _client() -> httpx.AsyncClient:
    loop = asyncio.get_running_loop()
    client = _clients.get(loop)
    if client is None or client.is_closed:
        client = _make_client()
        _clients[loop] = client
    return client


def base_url() -> str:
    return os.environ.get("KORA_API_BASE_URL", "http://localhost:8000/api/v1").rstrip(
        "/"
    )


async def post(path: str, body: dict, *, token: str, timeout: float) -> dict:
    """POST ``body`` to ``/{organisation_id}{path}`` and return the JSON reply."""

    organisation_id = body.get("organisation_id")
    scoped = f"/{organisation_id}{path}" if organisation_id else path
    response = await _client().post(
        f"{base_url()}{scoped}",
        json=body,
        headers={
            "Authorization": f"Bearer {token}",
            "X-Correlation-Id": str(body.get("correlation_id") or ""),
        },
        timeout=timeout,
    )
    response.raise_for_status()
    return response.json()


def worker_token() -> str:
    return os.environ.get("TEMPORAL_WORKER_TOKEN", "")

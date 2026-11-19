"""Shared activity HTTP helper over ``kora_http``."""

from temporal_worker.common import kora_http


async def activity_post(path: str, body: dict, *, timeout: float = 20.0) -> dict:
    return await kora_http.post(
        path, body, token=kora_http.worker_token(), timeout=timeout
    )

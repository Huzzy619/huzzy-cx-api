"""Activities call Django. This process does not import Django or retry HTTP."""

from __future__ import annotations

from temporalio import activity

from temporal_worker import kora_http


async def _post(path: str, body: dict) -> dict:
    return await kora_http.post(
        path, body, token=kora_http.worker_token(), timeout=20.0
    )


@activity.defn
async def execute_dag_node(payload: dict) -> dict:
    return await _post("/internal/workflows/node", payload)

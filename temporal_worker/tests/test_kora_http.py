"""The control-plane client is non-blocking and scopes paths by organisation."""

import asyncio
import json
import time

import httpx
import pytest

from temporal_worker.common import kora_http
from temporal_worker.postcall import activities as postcall_activities


def _install(monkeypatch, handler) -> None:
    monkeypatch.setattr(
        kora_http,
        "_make_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )

    monkeypatch.setenv("KORA_API_BASE_URL", "http://kora.test/api/v1")
    monkeypatch.setenv("TEMPORAL_WORKER_TOKEN", "worker-secret")


def test_activity_posts_to_org_scoped_path(monkeypatch):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"ok": True})

    _install(monkeypatch, handler)

    result = asyncio.run(
        postcall_activities.extract_core_wrapup(
            {
                "interaction_id": "ix-1",
                "organisation_id": "org-1",
                "correlation_id": "c1",
            }
        )
    )

    assert result == {"ok": True}
    request = seen[0]
    assert str(request.url) == "http://kora.test/api/v1/org-1/internal/postcall/extract"
    assert request.headers["Authorization"] == "Bearer worker-secret"
    assert request.headers["X-Correlation-Id"] == "c1"
    assert json.loads(request.content)["interaction_id"] == "ix-1"


def test_http_errors_propagate_for_temporal_retry(monkeypatch):
    _install(monkeypatch, lambda request: httpx.Response(503))

    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(
            postcall_activities.grade_qa(
                {"interaction_id": "ix-1", "organisation_id": "org-1"}
            )
        )


def test_concurrent_activities_do_not_block_each_other(monkeypatch):
    async def slow(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0.2)
        return httpx.Response(200, json={"ok": True})

    _install(monkeypatch, slow)
    payload = {"interaction_id": "ix-1", "organisation_id": "org-1"}

    async def _run():
        started = time.perf_counter()
        await asyncio.gather(
            *(postcall_activities.extract_deep(payload) for _ in range(5))
        )
        return time.perf_counter() - started

    elapsed = asyncio.run(_run())

    assert elapsed < 0.6

"""LiveKit Cloud Agent Simulations client (injectable for tests)."""

from __future__ import annotations

import logging
import uuid
from typing import Any, Protocol

import httpx
from django.conf import settings

logger = logging.getLogger(__name__)

_client: CloudSimulationsClient | None = None


class CloudSimulationsClient(Protocol):
    async def create_run(
        self,
        *,
        agent_name: str,
        scenario_group: dict[str, Any],
        mode: str,
        samples: int,
    ) -> dict[str, Any]: ...

    async def get_run(self, run_id: str) -> dict[str, Any]: ...

    async def get_run_summary(self, run_id: str) -> dict[str, Any]: ...


class MockCloudSimulationsClient:
    """Local / test double when Cloud credentials are unset."""

    def __init__(self) -> None:
        self._runs: dict[str, dict[str, Any]] = {}

    async def create_run(
        self,
        *,
        agent_name: str,
        scenario_group: dict[str, Any],
        mode: str,
        samples: int,
    ) -> dict[str, Any]:
        run_id = f"simrun_{uuid.uuid4().hex[:16]}"
        scenarios = scenario_group.get("scenarios") or []
        jobs = [
            {
                "scenarioId": row.get("id"),
                "passed": True,
                "samples": samples,
            }
            for row in scenarios
        ]
        payload = {
            "id": run_id,
            "status": "completed",
            "agentName": agent_name,
            "mode": mode.upper(),
            "jobs": jobs,
        }
        self._runs[run_id] = payload
        return payload

    async def get_run(self, run_id: str) -> dict[str, Any]:
        return self._runs.get(run_id) or {"id": run_id, "status": "completed"}

    async def get_run_summary(self, run_id: str) -> dict[str, Any]:
        run = await self.get_run(run_id)
        jobs = run.get("jobs") or []
        return {
            "passed": len(jobs),
            "failed": 0,
            "whatWentWell": ["Mock Cloud run completed locally."],
            "whatToImprove": [],
            "jobs": jobs,
        }


class HttpCloudSimulationsClient:
    def __init__(self) -> None:
        self.base = settings.LIVEKIT_CLOUD_URL.rstrip("/")
        self.project_id = settings.LIVEKIT_CLOUD_PROJECT_ID
        self.api_key = settings.LIVEKIT_CLOUD_API_KEY
        self.api_secret = settings.LIVEKIT_CLOUD_API_SECRET

    def _headers(self) -> dict[str, str]:
        # Project API key auth; exact header may vary by LiveKit Cloud version.
        return {
            "Authorization": f"Bearer {self.api_key}:{self.api_secret}",
            "Content-Type": "application/json",
        }

    async def create_run(
        self,
        *,
        agent_name: str,
        scenario_group: dict[str, Any],
        mode: str,
        samples: int,
    ) -> dict[str, Any]:
        url = f"{self.base}/v0/projects/{self.project_id}/simulation-runs"
        body = {
            "agentName": agent_name,
            "scenarioGroup": scenario_group,
            "conversationMode": "TEXT" if mode == "text" else "AUDIO",
            "samples": samples,
        }
        async with httpx.AsyncClient(timeout=60.0) as client:
            response = await client.post(url, headers=self._headers(), json=body)
        response.raise_for_status()
        return response.json()

    async def get_run(self, run_id: str) -> dict[str, Any]:
        url = f"{self.base}/v0/projects/{self.project_id}/simulation-runs/{run_id}"
        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.get(url, headers=self._headers())
        response.raise_for_status()
        return response.json()

    async def get_run_summary(self, run_id: str) -> dict[str, Any]:
        url = (
            f"{self.base}/v0/projects/{self.project_id}/simulation-runs/"
            f"{run_id}/summary"
        )
        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.get(url, headers=self._headers())
        if response.status_code == 400:
            return {}
        response.raise_for_status()
        return response.json()


def set_cloud_simulations_client(client: CloudSimulationsClient | None) -> None:
    global _client
    _client = client


def get_cloud_simulations_client() -> CloudSimulationsClient:
    global _client
    if _client is not None:
        return _client
    if (
        settings.LIVEKIT_CLOUD_PROJECT_ID
        and settings.LIVEKIT_CLOUD_API_KEY
        and settings.LIVEKIT_CLOUD_API_SECRET
    ):
        return HttpCloudSimulationsClient()
    return MockCloudSimulationsClient()

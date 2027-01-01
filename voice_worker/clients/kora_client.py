"""Thin HTTP client for the Kora CX internal voice API.

The worker owns no business logic: it asks the platform to initialise
sessions, execute tools and record events. Every tool the model can call maps
to exactly one method here. The client is async so it never blocks the LiveKit
event loop.
"""

import functools
import logging
import ssl
from typing import Any

import httpx

from voice_worker.config.settings import WorkerSettings

logger = logging.getLogger(__name__)


@functools.cache
def shared_ssl_context() -> ssl.SSLContext:
    """One TLS context per process, built in the worker's prewarm.

    Loading the CA bundle holds the GIL for tens of milliseconds; done per
    client, it would happen on the event loop at the start of each call.
    """

    return httpx.create_ssl_context()


class KoraApiError(RuntimeError):
    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(f"Kora API error {status_code}: {detail}")
        self.status_code = status_code
        self.detail = detail


class KoraClient:
    def __init__(
        self, settings: WorkerSettings, *, client: httpx.AsyncClient | None = None
    ) -> None:
        self._settings = settings
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            base_url=settings.kora_api_base_url,
            headers={"Authorization": f"Bearer {settings.voice_worker_token}"},
            timeout=settings.tool_timeout_seconds,
            verify=shared_ssl_context(),
        )

        self._organisation_id: str | None = None
        # Set after initialise. The shared token is refused everywhere else.
        self._session_headers: dict[str, str] = {}

    def _scoped(self, path: str) -> str:
        if self._organisation_id:
            return f"/{self._organisation_id}{path}"
        return path

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def __aenter__(self) -> "KoraClient":
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    async def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        response = await self._client.post(
            self._scoped(path), json=payload, headers=self._session_headers
        )
        if response.status_code >= 400:
            raise KoraApiError(response.status_code, response.text)

        return response.json()

    async def initialize_session(
        self,
        *,
        provider_connection_id: str,
        provider_call_id: str,
        room_name: str,
        language: str | None = None,
        voice_agent_version_id: str | None = None,
        voice_agent_id: str | None = None,
        simulation: bool = False,
        sip: dict[str, str] | None = None,
        outbound: dict[str, str] | None = None,
        caller_number: str = "",
    ) -> dict[str, Any]:
        """Register the call with the API and get the agent's settings.

        The client then switches to a token for this session only, so later requests
        cannot touch another call.
        """

        payload: dict[str, Any] = {
            "provider_connection_id": provider_connection_id,
            "provider_call_id": provider_call_id,
            "room_name": room_name,
            "simulation": simulation,
        }

        if language:
            payload["language"] = language
        if voice_agent_version_id:
            payload["voice_agent_version_id"] = voice_agent_version_id
        if voice_agent_id:
            payload["voice_agent_id"] = voice_agent_id
        if sip:
            payload["sip"] = sip
        if outbound:
            payload["outbound"] = outbound
        if caller_number and simulation:
            payload["caller_number"] = caller_number

        result = await self._client.post(
            "/internal/voice/sessions/initialize", json=payload
        )
        if result.status_code >= 400:
            raise KoraApiError(result.status_code, result.text)

        body = result.json()
        await self._use_session_token(
            voice_session_id=str(body.get("voice_session_id") or ""),
            room_name=room_name,
        )
        organisation_id = body.get("organisation_id")
        if organisation_id:
            self._organisation_id = str(organisation_id)

        return body

    async def _use_session_token(
        self, *, voice_session_id: str, room_name: str
    ) -> None:
        response = await self._client.post(
            "/internal/voice/credentials",
            json={"voice_session_id": voice_session_id, "room_name": room_name},
        )
        if response.status_code >= 400:
            raise KoraApiError(response.status_code, response.text)

        self._session_headers = {"Authorization": f"Bearer {response.json()['token']}"}

    async def use_session(
        self, *, voice_session_id: str, organisation_id: str, room_name: str
    ) -> None:
        """Act for a session the platform has already opened."""

        await self._use_session_token(
            voice_session_id=voice_session_id, room_name=room_name
        )
        self._organisation_id = organisation_id

    async def report_call_outcome(
        self, *, voice_session_id: str, outcome: str
    ) -> dict[str, Any]:
        """What happened on a call that a person placed."""

        return await self._post(
            f"/internal/voice/sessions/{voice_session_id}/call-outcome",
            {"outcome": outcome},
        )

    async def search_knowledge(
        self,
        *,
        voice_session_id: str,
        query: str,
        idempotency_key: str,
        sub_agent: str = "",
    ) -> dict[str, Any]:
        payload = {
            "voice_session_id": voice_session_id,
            "query": query,
            "idempotency_key": idempotency_key,
        }

        if sub_agent:
            # The platform searches this sub-agent's own sources, if it has any.
            payload["sub_agent"] = sub_agent

        return await self._post("/internal/voice/tools/knowledge", payload)

    async def verify_identity(
        self,
        *,
        voice_session_id: str,
        factor: str,
        idempotency_key: str,
        method: str = "factor",
    ) -> dict[str, Any]:
        return await self._post(
            "/internal/voice/tools/verify-identity",
            {
                "voice_session_id": voice_session_id,
                "factor": factor,
                "method": method,
                "idempotency_key": idempotency_key,
            },
        )

    async def triage(
        self,
        *,
        voice_session_id: str,
        transcript: str,
        history: str = "",
    ) -> dict[str, Any]:
        try:
            return await self._post(
                "/internal/voice/triage",
                {
                    "voice_session_id": voice_session_id,
                    "transcript": transcript,
                    "history": history,
                },
            )
        except Exception:
            logger.exception("Voice triage failed; leaving the reply running")
            return {"route": "continue", "confidence": 0.0, "source": "jev_miss"}

    async def support_case(
        self,
        *,
        voice_session_id: str,
        idempotency_key: str,
        reference: str | None = None,
        subject: str | None = None,
    ) -> dict[str, Any]:
        return await self._post(
            "/internal/voice/tools/support-cases",
            {
                "voice_session_id": voice_session_id,
                "idempotency_key": idempotency_key,
                "reference": reference,
                "subject": subject,
            },
        )

    async def request_handoff(
        self,
        *,
        voice_session_id: str,
        queue_id: str | None = None,
        reason: str = "",
    ) -> dict[str, Any]:
        return await self._post(
            "/internal/routing/escalate",
            {
                "voice_session_id": voice_session_id,
                "queue_id": queue_id,
                "reason": reason,
            },
        )

    async def record_event(
        self,
        *,
        voice_session_id: str,
        event_type: str,
        source_event_id: str,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return await self._post(
            f"/internal/voice/sessions/{voice_session_id}/events",
            {
                "event_type": event_type,
                "source_event_id": source_event_id,
                "payload": payload or {},
            },
        )

    async def live_line(
        self,
        *,
        voice_session_id: str,
        role: str,
        text: str,
        spoken_at: float | None = None,
    ) -> dict[str, Any]:
        """A final line of the call, for whoever watches it live (AK06)."""

        return await self._post(
            f"/internal/voice/sessions/{voice_session_id}/lines",
            {"role": role, "text": text[:4000], "spoken_at": spoken_at},
        )

    async def end_session(
        self,
        *,
        voice_session_id: str,
        reason: str = "",
    ) -> dict[str, Any]:
        return await self._post(
            f"/internal/voice/sessions/{voice_session_id}/end",
            {"reason": reason},
        )

    async def hang_up(self, *, voice_session_id: str) -> dict[str, Any]:
        return await self._post(
            f"/internal/voice/sessions/{voice_session_id}/hangup",
            {},
        )

    async def report_dial_outcome(
        self,
        *,
        voice_session_id: str,
        attempt_id: str,
        status: str,
        sip_status_code: int = 0,
    ) -> dict[str, Any]:
        return await self._post(
            f"/internal/voice/sessions/{voice_session_id}/dial-outcome",
            {
                "attempt_id": attempt_id,
                "status": status,
                "sip_status_code": sip_status_code,
            },
        )

    async def start_egress(self, *, voice_session_id: str) -> dict[str, Any]:
        return await self._post(
            f"/internal/voice/sessions/{voice_session_id}/start-egress",
            {},
        )

    async def run_voice_tool(
        self,
        *,
        voice_session_id: str,
        tool_name: str,
        idempotency_key: str,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        response = await self._client.post(
            self._scoped("/internal/voice/tools/run"),
            json={
                "voice_session_id": voice_session_id,
                "tool_name": tool_name,
                "idempotency_key": idempotency_key,
                "payload": payload or {},
            },
            headers=self._session_headers,
        )

        if response.status_code >= 400:
            try:
                body = response.json()
            except ValueError:
                raise KoraApiError(response.status_code, response.text) from None

            if body.get("code") in {"idv_required", "tool_timeout"}:
                return body

            raise KoraApiError(response.status_code, response.text)

        return response.json()

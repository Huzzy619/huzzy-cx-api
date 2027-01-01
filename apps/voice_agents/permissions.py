"""Authentication for the internal voice worker API.

Two credential types are accepted:

* a short-lived, session-bound JWT minted by the control plane
  (``apps.voice_agents.tokens``) that must carry ``token_kind=voice_worker``,
  the ``voice.worker`` scope and a valid signature/lifetime;
* the shared secret (``VOICE_WORKER_TOKEN``), accepted only where a worker
  starts a session or fetches that session's token. Compared in constant time.

Both paths fail closed: anything unexpected is rejected.
"""

import hmac
from dataclasses import dataclass, field
from datetime import UTC, datetime

from django.conf import settings

from apps.common.org_path import require_path_organisation
from apps.common.security import AsyncHttpBearer
from apps.identity.tokens import TokenError, decode_access_token
from apps.voice_agents.tokens import CLAIM_KIND, CLAIM_SCOPE


@dataclass(frozen=True)
class VoiceWorkerPrincipal:
    worker_id: str
    kind: str = "voice_worker"
    organisation_id: str | None = None
    voice_agent_id: str | None = None
    session_id: str | None = None
    room_name: str = ""
    expires_at: datetime | None = None
    raw: dict = field(default_factory=dict)


class VoiceWorkerAuth(AsyncHttpBearer):
    """Session-bound tokens everywhere.

    ``allow_shared`` is for the two routes a worker needs before it has one:
    starting a session and asking for that session's token. The shared token
    names no tenant, so it must never reach anything else.
    """

    def __init__(self, *, allow_shared: bool = False) -> None:
        super().__init__()
        self._allow_shared = allow_shared

    async def authenticate(self, request, token):  # noqa: ARG002
        if not token:
            return None

        session_bound = self._authenticate_session_bound(token)
        if session_bound is not None:
            require_path_organisation(request, session_bound.organisation_id)
            return session_bound

        if not self._allow_shared:
            return None

        return self._authenticate_legacy_shared_secret(token)

    def _authenticate_session_bound(self, token: str) -> VoiceWorkerPrincipal | None:
        """Accept a token that is good for one voice session only.

        Returns nothing for any other token, so the next kind of sign-in can be tried.
        """

        try:
            payload = decode_access_token(token)
        except TokenError:
            return None

        if payload.get("token_kind") != CLAIM_KIND:
            return None
        if CLAIM_SCOPE not in str(payload.get("scope", "")):
            return None

        agent_id = payload.get("agent_id")
        if not agent_id or not payload.get("session_id"):
            return None

        org = payload.get("org_id") or payload.get("organisation_id")
        exp = payload.get("exp")
        expires_at = None

        if exp is not None:
            try:
                expires_at = datetime.fromtimestamp(float(exp), tz=UTC)
            except TypeError, ValueError:
                expires_at = None

        return VoiceWorkerPrincipal(
            worker_id=str(payload.get("sub", "")),
            organisation_id=str(org) if org else None,
            voice_agent_id=str(agent_id),
            session_id=(
                str(payload["session_id"]) if payload.get("session_id") else None
            ),
            room_name=str(payload.get("room_name", "")),
            expires_at=expires_at,
            raw=payload,
        )

    def _authenticate_legacy_shared_secret(
        self, token: str
    ) -> VoiceWorkerPrincipal | None:
        expected = settings.VOICE_WORKER_TOKEN
        if not expected:
            return None
        if not hmac.compare_digest(token, expected):
            return None

        return VoiceWorkerPrincipal(worker_id="voice-worker")

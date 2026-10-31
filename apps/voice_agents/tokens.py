"""Short-lived, session-bound credentials for the LiveKit voice worker.

The worker never holds a long-lived secret for the control plane. Instead the
control plane mints a brief token scoped to one voice session (LiveKit job),
and the worker authenticates to every internal endpoint with it. The token
carries ``token_kind=voice_worker`` so it can never be accepted by the public
user API (see ``apps.common.security.UniversalAuthBearer``).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from django.conf import settings

from apps.identity.tokens import issue_access_token

CLAIM_KIND = "voice_worker"
CLAIM_SCOPE = "voice.worker"


def voice_worker_token_ttl_seconds() -> int:
    return int(getattr(settings, "VOICE_WORKER_TOKEN_TTL_SECONDS", 900))


def issue_voice_worker_token(
    *,
    organisation_id,
    voice_agent_id,
    session_id,
    room_name: str = "",
    ttl_seconds: int | None = None,
    now: datetime | None = None,
) -> tuple[str, datetime]:
    """Mint a session-bound worker token. Returns ``(token, expires_at)``."""

    lifetime = ttl_seconds or voice_worker_token_ttl_seconds()
    issued_at = now or datetime.now(tz=UTC)
    expires_at = issued_at + timedelta(seconds=lifetime)
    token = issue_access_token(
        subject=f"{CLAIM_KIND}:{voice_agent_id}",
        organisation_id=str(organisation_id),
        ttl_seconds=lifetime,
        now=issued_at,
        is_service=True,
        scopes=[CLAIM_SCOPE],
        extra_claims={
            "token_kind": CLAIM_KIND,
            "scope": CLAIM_SCOPE,
            "agent_id": str(voice_agent_id),
            "session_id": str(session_id),
            "room_name": room_name,
        },
    )
    return token, expires_at

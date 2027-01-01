"""Access JWT and opaque refresh-token helpers."""

import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import jwt
from django.conf import settings


class TokenError(Exception):
    """Raised when a token is missing, malformed, expired or not trusted."""


def _access_ttl() -> int:
    return int(getattr(settings, "AUTH_ACCESS_TOKEN_TTL_SECONDS", 900))


def _refresh_ttl() -> int:
    return int(getattr(settings, "AUTH_REFRESH_TOKEN_TTL_SECONDS", 7 * 24 * 3600))


def _algorithm() -> str:
    return str(getattr(settings, "AUTH_JWT_ALGORITHM", "HS256"))


def _signing_key() -> str:
    private = getattr(settings, "AUTH_JWT_PRIVATE_KEY", "") or ""
    if private:
        return private

    secret = getattr(settings, "AUTH_JWT_SECRET", "") or getattr(
        settings, "AUTH_TOKEN_SECRET", ""
    )
    if not secret:
        raise TokenError("AUTH_JWT_SECRET is not configured.")

    return str(secret)


def _verify_key() -> str:
    public = getattr(settings, "AUTH_JWT_PUBLIC_KEY", "") or ""
    if public:
        return public

    return _signing_key()


def hash_token(plaintext: str) -> str:
    return hashlib.sha256(plaintext.encode("utf-8")).hexdigest()


def generate_refresh_token() -> str:
    return secrets.token_urlsafe(32)


def issue_access_token(
    *,
    subject: str,
    organisation_id: str,
    role: str | None = None,
    membership_id: str | None = None,
    scopes: list[str] | None = None,
    is_service: bool = False,
    service_type: str | None = None,
    ttl_seconds: int | None = None,
    extra_claims: dict[str, Any] | None = None,
    now: datetime | None = None,
    signing_key: str | None = None,
) -> str:
    """Sign an access token.

    ``extra_claims`` is applied last and can replace any standard claim, so never
    fill it from user input.
    """

    issued = now or datetime.now(tz=UTC)
    lifetime = ttl_seconds if ttl_seconds is not None else _access_ttl()
    expires = issued + timedelta(seconds=lifetime)
    payload: dict[str, Any] = {
        "sub": str(subject),
        "org_id": str(organisation_id),
        "exp": int(expires.timestamp()),
        "iat": int(issued.timestamp()),
        "jti": str(uuid4()),
        "is_service": is_service,
        "scopes": list(scopes or []),
    }

    if role:
        payload["role"] = role
    if membership_id:
        payload["membership_id"] = str(membership_id)
    if service_type:
        payload["service_type"] = service_type
    if extra_claims:
        payload.update(extra_claims)

    key = signing_key or _signing_key()
    return jwt.encode(payload, key, algorithm=_algorithm())


def decode_access_token(token: str) -> dict[str, Any]:
    if not token:
        raise TokenError("No token was supplied.")
    try:
        return jwt.decode(
            token,
            _verify_key(),
            algorithms=[_algorithm()],
            options={"require": ["exp", "sub"]},
            leeway=int(getattr(settings, "AUTH_TOKEN_LEEWAY_SECONDS", 10)),
        )
    except jwt.PyJWTError as exc:
        raise TokenError(f"Invalid or expired authentication token: {exc}") from exc


def issue_temp_mfa_token(
    *, user_id: str, membership_id: str, ttl_seconds: int = 300
) -> str:
    return issue_access_token(
        subject=str(user_id),
        organisation_id="",  # filled after MFA from membership
        membership_id=str(membership_id),
        role=None,
        scopes=[],
        ttl_seconds=ttl_seconds,
        extra_claims={"token_kind": "mfa_challenge", "org_id": None},
    )


def refresh_cookie_name() -> str:
    return str(getattr(settings, "AUTH_REFRESH_COOKIE_NAME", "kora_refresh"))


def refresh_ttl_seconds() -> int:
    return _refresh_ttl()

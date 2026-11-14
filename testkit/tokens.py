"""Test-only JWT helpers (formerly apps.organisations.tokens)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from apps.common.permissions import permissions_for_role
from apps.identity.tokens import (
    TokenError,
    decode_access_token,
    issue_access_token,
)


class TokenClaims:
    def __init__(self, payload: dict[str, Any]):
        self.subject = str(payload.get("sub", ""))
        self.jti = str(payload["jti"]) if payload.get("jti") else None
        self.issuer = str(payload["iss"]) if payload.get("iss") else None
        aud = payload.get("aud")
        self.audience = str(aud) if isinstance(aud, str) else None
        org = payload.get("org_id") or payload.get("organisation_id")
        self.organisation_id = str(org) if org else None
        self.role = str(payload["role"]) if payload.get("role") else None
        self.issued_at = _to_datetime(payload.get("iat"))
        self.expires_at = _to_datetime(payload.get("exp"))
        self.raw = payload


def _to_datetime(value: Any) -> datetime | None:
    try:
        return datetime.fromtimestamp(float(value), tz=UTC)
    except TypeError, ValueError:
        return None


def decode_token(token: str) -> TokenClaims:
    return TokenClaims(decode_access_token(token))


def issue_hs256_token(
    *,
    subject: str,
    organisation_id: str | None = None,
    role: str | None = None,
    secret: str | None = None,
    audience: str | None = None,  # noqa: ARG001
    issuer: str | None = None,  # noqa: ARG001
    ttl_seconds: int | None = None,
    now: datetime | None = None,
    extra_claims: dict[str, Any] | None = None,
    membership_id: str | None = None,
) -> str:
    """Mint an access JWT for tests. Async tests use ``aissue_hs256_token``."""

    membership = _memberships(subject, organisation_id, membership_id).first()
    return _mint(
        membership,
        subject=subject,
        organisation_id=organisation_id,
        role=role,
        secret=secret,
        ttl_seconds=ttl_seconds,
        now=now,
        extra_claims=extra_claims,
        membership_id=membership_id,
    )


async def aissue_hs256_token(
    *,
    subject: str,
    organisation_id: str | None = None,
    role: str | None = None,
    secret: str | None = None,
    ttl_seconds: int | None = None,
    now: datetime | None = None,
    extra_claims: dict[str, Any] | None = None,
    membership_id: str | None = None,
) -> str:
    membership = await _memberships(subject, organisation_id, membership_id).afirst()
    return _mint(
        membership,
        subject=subject,
        organisation_id=organisation_id,
        role=role,
        secret=secret,
        ttl_seconds=ttl_seconds,
        now=now,
        extra_claims=extra_claims,
        membership_id=membership_id,
    )


def _memberships(subject, organisation_id, membership_id):
    from apps.identity.models import OrganisationMembership

    if membership_id:
        return OrganisationMembership.objects.filter(id=membership_id)
    filters = {
        "user_id": subject,
        "status": OrganisationMembership.Status.ACTIVE,
    }
    if organisation_id:
        filters["organisation_id"] = organisation_id
    return OrganisationMembership.objects.filter(**filters)


def _mint(
    membership,
    *,
    subject: str,
    organisation_id: str | None,
    role: str | None,
    secret: str | None,
    ttl_seconds: int | None,
    now: datetime | None,
    extra_claims: dict[str, Any] | None,
    membership_id: str | None,
) -> str:
    claims = dict(extra_claims or {})
    if membership is not None:
        organisation_id = str(membership.organisation_id)
        membership_id = str(membership.id)
        role = role or membership.role
        scopes = list(permissions_for_role(membership.role))
    else:
        organisation_id = str(organisation_id or claims.get("org_id") or "")
        scopes = list(claims.get("scopes") or [])

    return issue_access_token(
        subject=str(subject),
        organisation_id=organisation_id or "00000000-0000-0000-0000-000000000000",
        role=role,
        membership_id=membership_id,
        scopes=scopes,
        is_service=bool(claims.get("is_service", False)),
        ttl_seconds=ttl_seconds,
        now=now,
        extra_claims=claims,
        signing_key=secret,
    )


__all__ = [
    "TokenClaims",
    "TokenError",
    "aissue_hs256_token",
    "decode_token",
    "issue_hs256_token",
]

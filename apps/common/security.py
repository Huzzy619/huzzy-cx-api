"""Universal bearer authentication and security context."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import UTC, datetime

from django.utils import timezone
from ninja.security import HttpBearer

from apps.common.permissions import permissions_for_role
from apps.identity.tokens import TokenError, decode_access_token


@dataclass
class SecurityContext:
    user_id: str | None
    organisation_id: str
    membership_id: str | None
    role: str | None
    scopes: list[str] = field(default_factory=list)
    is_service: bool = False
    token_jti: str | None = None
    expires_at: object | None = None
    mfa_verified: bool = True

    def has_permission(self, permission: str) -> bool:
        return permission in self.scopes

    def require(self, permission: str) -> None:
        from apps.common.exceptions import PermissionDeniedError

        if not self.has_permission(permission):
            raise PermissionDeniedError(
                f"Missing permission: {permission}",
                required_permission=permission,
                role=self.role,
            )


class UniversalAuthBearer(HttpBearer):
    """Authenticate developer API keys or signed access JWTs."""

    def authenticate(self, request, token: str) -> SecurityContext | None:
        from django.core.exceptions import PermissionDenied

        try:
            if token.startswith("kora_"):
                context = self._authenticate_api_key(token)
            else:
                context = self._authenticate_jwt(request, token)
        except (TokenError, PermissionDenied):
            return None
        request.security_context = context
        return context

    def _authenticate_jwt(self, request, token: str) -> SecurityContext:
        from django.core.exceptions import PermissionDenied

        from apps.developer.models import ServiceAccount
        from apps.identity.models import OrganisationMembership

        payload = decode_access_token(token)
        jti = str(payload.get("jti") or "")
        if jti and _access_token_revoked(jti):
            raise PermissionDenied("Access token has been revoked.")
        if payload.get("token_kind") == "mfa_challenge":
            raise PermissionDenied("MFA challenge token cannot access API routes.")
        if payload.get("token_kind") == "voice_worker":
            # Session-bound voice worker tokens use the dedicated worker auth.
            raise PermissionDenied("Voice worker tokens cannot authenticate users.")

        org_id = payload.get("org_id") or payload.get("organisation_id")
        if not org_id:
            raise PermissionDenied("Malformed token: Missing organisation claim.")

        if payload.get("is_service"):
            client_id = payload.get("sub")
            account = (
                ServiceAccount.objects.select_related("organisation")
                .filter(client_id=client_id, is_active=True, organisation_id=org_id)
                .first()
            )
            if not account:
                raise PermissionDenied("Service account is not active.")
            context = SecurityContext(
                user_id=None,
                organisation_id=str(org_id),
                membership_id=None,
                role="service_account",
                scopes=list(payload.get("scopes") or account.scopes or []),
                is_service=True,
                token_jti=jti or None,
                expires_at=_expires_at(payload),
            )
            request.security_context = context
            return context

        membership = (
            OrganisationMembership.objects.select_related("user", "organisation")
            .filter(
                id=payload.get("membership_id"),
                organisation_id=org_id,
                status=OrganisationMembership.Status.ACTIVE,
                user__is_active=True,
            )
            .first()
        )
        if not membership:
            raise PermissionDenied(
                "User is not an active member of the designated organisation."
            )
        if not membership.organisation.is_active:
            raise PermissionDenied("Organisation is not active.")

        role_scopes = permissions_for_role(membership.role)
        token_scopes = payload.get("scopes") or []
        scopes = list(role_scopes) if not token_scopes else list(token_scopes)

        context = SecurityContext(
            user_id=str(membership.user_id),
            organisation_id=str(org_id),
            membership_id=str(membership.id),
            role=membership.role,
            scopes=scopes,
            is_service=False,
            token_jti=jti or None,
            expires_at=_expires_at(payload),
            mfa_verified=bool(payload.get("mfa_verified", True)),
        )
        request.security_context = context
        return context

    def _authenticate_api_key(self, token: str) -> SecurityContext:
        from django.core.exceptions import PermissionDenied

        from apps.developer.models import APIKey

        key_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
        api_key = (
            APIKey.objects.select_related("organisation")
            .filter(key_hash=key_hash, is_active=True)
            .first()
        )
        if not api_key:
            raise PermissionDenied("Invalid API key.")
        if api_key.expires_at and api_key.expires_at < timezone.now():
            raise PermissionDenied("API key expired.")
        if not api_key.organisation.is_active:
            raise PermissionDenied("Organisation is not active.")

        api_key.last_used_at = timezone.now()
        api_key.save(update_fields=["last_used_at"])

        return SecurityContext(
            user_id=None,
            organisation_id=str(api_key.organisation_id),
            membership_id=None,
            role="api_consumer",
            scopes=list(api_key.scopes or []),
            is_service=True,
        )


def _expires_at(payload: dict):
    raw = payload.get("exp")
    if raw is None:
        return None
    return datetime.fromtimestamp(int(raw), tz=UTC)


def _access_token_revoked(jti: str) -> bool:
    from apps.identity.models import RevokedAccessToken

    return RevokedAccessToken.objects.filter(
        jti=jti,
        expires_at__gt=timezone.now(),
    ).exists()


def resolve_security_context_from_token(*, token: str) -> SecurityContext:
    """Resolve a SecurityContext for WebSocket / non-Ninja callers."""

    auth = UniversalAuthBearer()

    class _Req:
        security_context = None

    request = _Req()
    context = auth.authenticate(request, token)
    if context is None:
        raise TokenError("Invalid or expired authentication token.")
    return context

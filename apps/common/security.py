"""Universal bearer authentication and security context."""

import hashlib
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import wraps
from inspect import iscoroutinefunction
from typing import Any

from django.core.exceptions import PermissionDenied
from django.utils import timezone
from ninja.security import HttpBearer

from apps.common.org_path import require_path_organisation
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
    api_key_id: str | None = None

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


def require_permission(*permissions: str) -> Callable[[Any], Any]:
    """Guard a route before its body runs.

    Use ``@require_permission(Permission.X)`` directly above the handler. The
    check happens before the handler executes, so the body cannot accidentally
    run without the permission.
    """

    def decorator(func: Any) -> Any:
        if iscoroutinefunction(func):

            @wraps(func)
            async def async_wrapper(request: Any, *args: Any, **kwargs: Any) -> Any:
                for permission in permissions:
                    request.auth.require(permission)
                return await func(request, *args, **kwargs)

            return async_wrapper

        @wraps(func)
        def sync_wrapper(request: Any, *args: Any, **kwargs: Any) -> Any:
            for permission in permissions:
                request.auth.require(permission)
            return func(request, *args, **kwargs)

        return sync_wrapper

    return decorator


class AsyncHttpBearer(HttpBearer):
    """Bearer auth whose ``authenticate`` is a coroutine.

    Ninja awaits ``is_async`` callbacks for async operations (no thread hop)
    and runs them through ``async_to_sync`` for sync operations.
    """

    is_async = True

    async def __call__(self, request):
        auth_value = request.headers.get(self.header)
        if not auth_value:
            return None
        parts = auth_value.split(" ")
        if parts[0].lower() != self.openapi_scheme:
            return None
        return await self.authenticate(request, " ".join(parts[1:]))

    async def authenticate(self, request, token: str):  # pragma: no cover
        raise NotImplementedError


class UniversalAuthBearer(AsyncHttpBearer):
    """Authenticate developer API keys or signed access JWTs.

    ``allow_api_keys=False`` marks a router as control-plane only: ``kora_``
    keys get a plain 401 there, so a public key can never reach it.

    """

    openapi_bearerFormat = "Kora API key (kora_live_ / kora_test_) or JWT"
    openapi_description = (
        "Send `Authorization: Bearer <token>`. Public API keys are scoped and "
        "rate limited per key; exceeding the window returns 429 with a "
        "`Retry-After` header."
    )

    def __init__(self, *, allow_api_keys: bool = True) -> None:
        super().__init__()
        self.allow_api_keys = allow_api_keys

    async def authenticate(self, request, token: str) -> SecurityContext | None:

        if token.startswith("kora_") and not self.allow_api_keys:
            return None
        try:
            if token.startswith("kora_"):
                context = await self._authenticate_api_key(token)
            else:
                context = await self._authenticate_jwt(token)
        except TokenError, PermissionDenied:
            if token.startswith("kora_"):
                from apps.developer.ratelimit import record_api_outcome

                await record_api_outcome(401)
            return None
        require_path_organisation(request, context.organisation_id)
        request.security_context = context
        return context

    async def _authenticate_jwt(self, token: str) -> SecurityContext:

        from apps.developer.models import ServiceAccount
        from apps.identity.models import OrganisationMembership

        payload = decode_access_token(token)
        jti = str(payload.get("jti") or "")
        if jti and await _access_token_revoked(jti):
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
            account = await (
                ServiceAccount.objects.select_related("organisation")
                .filter(client_id=client_id, is_active=True, organisation_id=org_id)
                .afirst()
            )
            if not account:
                raise PermissionDenied("Service account is not active.")
            return SecurityContext(
                user_id=None,
                organisation_id=str(org_id),
                membership_id=None,
                role="service_account",
                scopes=list(payload.get("scopes") or account.scopes or []),
                is_service=True,
                token_jti=jti or None,
                expires_at=_expires_at(payload),
            )

        membership = await (
            OrganisationMembership.objects.select_related("user", "organisation")
            .filter(
                id=payload.get("membership_id"),
                organisation_id=org_id,
                status=OrganisationMembership.Status.ACTIVE,
                user__is_active=True,
            )
            .afirst()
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

        return SecurityContext(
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

    async def _authenticate_api_key(self, token: str) -> SecurityContext:
        from apps.billing.services.entitlements import require_plan_entitlement
        from apps.developer.models import APIKey

        key_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
        api_key = await (
            APIKey.objects.select_related("organisation")
            .filter(key_hash=key_hash, is_active=True)
            .afirst()
        )
        if not api_key:
            raise PermissionDenied("Invalid API key.")
        if api_key.expires_at and api_key.expires_at < timezone.now():
            raise PermissionDenied("API key expired.")
        if not api_key.organisation.is_active:
            raise PermissionDenied("Organisation is not active.")
        await require_plan_entitlement(
            organisation_id=api_key.organisation_id,
            entitlement="developer_api",
        )

        from apps.developer.ratelimit import check_rate_limit

        # Raises RateLimitedError (429 + Retry-After) when the window is spent.
        await check_rate_limit(str(api_key.id))

        api_key.last_used_at = timezone.now()
        await api_key.asave(update_fields=["last_used_at"])

        return SecurityContext(
            user_id=None,
            organisation_id=str(api_key.organisation_id),
            membership_id=None,
            role="api_consumer",
            scopes=list(api_key.scopes or []),
            is_service=True,
            api_key_id=str(api_key.id),
        )


def _expires_at(payload: dict):
    raw = payload.get("exp")
    if raw is None:
        return None
    return datetime.fromtimestamp(int(raw), tz=UTC)


async def _access_token_revoked(jti: str) -> bool:
    from apps.identity.models import RevokedAccessToken

    return await RevokedAccessToken.objects.filter(
        jti=jti,
        expires_at__gt=timezone.now(),
    ).aexists()


async def resolve_security_context_from_token(
    *, token: str, allow_api_keys: bool = True
) -> SecurityContext:
    """Resolve a SecurityContext for WebSocket / non-Ninja callers.

    WebSockets pass ``allow_api_keys=False``: they serve user sessions only.
    """

    class _Req:
        security_context = None
        path = ""

    context = await UniversalAuthBearer(allow_api_keys=allow_api_keys).authenticate(
        _Req(), token
    )
    if context is None:
        raise TokenError("Invalid or expired authentication token.")
    return context

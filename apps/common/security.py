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
    # Device session the access token was issued to (``dvc`` claim; humans only).
    device_session_id: str | None = None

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

            # Read by Ask Kora's tool coverage report (ASK-TOOL-21).
            async_wrapper.required_permissions = permissions  # type: ignore[attr-defined]
            return async_wrapper

        @wraps(func)
        def sync_wrapper(request: Any, *args: Any, **kwargs: Any) -> Any:
            for permission in permissions:
                request.auth.require(permission)
            return func(request, *args, **kwargs)

        sync_wrapper.required_permissions = permissions  # type: ignore[attr-defined]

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
        """Turn an access token into the caller's identity and permissions.

        Tokens made for one purpose (the MFA step, the voice worker, connected apps)
        are refused, even though they are validly signed.

        Membership is looked up on every request, through a short cache, so removing
        someone works before their token expires. Permissions are the token's scopes
        cut down to what the role allows today, so an old token cannot keep rights the
        role has lost.
        """

        from apps.identity.cache import (
            membership_snapshot_cache,
            service_account_snapshot_cache,
        )

        payload = decode_access_token(token)
        jti = str(payload.get("jti") or "")
        if jti and await _access_token_revoked(jti):
            raise PermissionDenied("Access token has been revoked.")
        if payload.get("token_kind") == "mfa_challenge":
            raise PermissionDenied("MFA challenge token cannot access API routes.")
        if payload.get("token_kind") == "voice_worker":
            # Session-bound voice worker tokens use the dedicated worker auth.
            raise PermissionDenied("Voice worker tokens cannot authenticate users.")
        if payload.get("token_kind") == "connected_app":
            # AI apps reach Kora only through our MCP server (apps/mcp_server).
            raise PermissionDenied("Connected app tokens only work through MCP.")

        org_id = payload.get("org_id") or payload.get("organisation_id")
        if not org_id:
            raise PermissionDenied("Malformed token: Missing organisation claim.")

        if payload.get("is_service"):
            account = await service_account_snapshot_cache.asnapshot(
                str(payload.get("sub") or "")
            )
            if not account or account["organisation_id"] != str(org_id):
                raise PermissionDenied("Service account is not active.")

            return SecurityContext(
                user_id=None,
                organisation_id=str(org_id),
                membership_id=None,
                role="service_account",
                scopes=list(payload.get("scopes") or account["scopes"] or []),
                is_service=True,
                token_jti=jti or None,
                expires_at=_expires_at(payload),
            )

        membership_id = str(payload.get("membership_id") or "")
        membership = (
            await membership_snapshot_cache.asnapshot(membership_id)
            if membership_id
            else None
        )
        if (
            not membership
            or membership["organisation_id"] != str(org_id)
            or not membership["active"]
        ):
            raise PermissionDenied(
                "User is not an active member of the designated organisation."
            )

        if not membership["organisation_active"]:
            raise PermissionDenied("Organisation is not active.")

        # The role decides, not the token: a demotion must take effect at once.
        role_scopes = permissions_for_role(membership["role"])
        token_scopes = payload.get("scopes") or role_scopes
        scopes = [scope for scope in token_scopes if scope in role_scopes]

        return SecurityContext(
            user_id=membership["user_id"],
            organisation_id=str(org_id),
            membership_id=membership_id,
            role=membership["role"],
            scopes=scopes,
            is_service=False,
            token_jti=jti or None,
            expires_at=_expires_at(payload),
            mfa_verified=bool(payload.get("mfa_verified", True)),
            device_session_id=payload.get("dvc") or None,
        )

    async def _authenticate_api_key(self, token: str) -> SecurityContext:
        from apps.billing.services.plans.entitlements import require_plan_entitlement
        from apps.developer.models import APIKey
        from apps.identity.cache import api_key_snapshot_cache

        key_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
        api_key = await api_key_snapshot_cache.asnapshot(key_hash)
        if not api_key:
            raise PermissionDenied("Invalid API key.")
        if api_key["expires_at"] and api_key["expires_at"] < timezone.now():
            raise PermissionDenied("API key expired.")
        if not api_key["organisation_active"]:
            raise PermissionDenied("Organisation is not active.")

        await require_plan_entitlement(
            organisation_id=api_key["organisation_id"],
            entitlement="developer_api",
        )

        from apps.developer.ratelimit import check_rate_limit

        # Raises RateLimitedError (429 + Retry-After) when the window is spent.
        await check_rate_limit(api_key["id"])

        # At most one write a minute per key; ``update`` sends no signal, so
        # the cached snapshot stays.
        if await api_key_snapshot_cache.ashould_record_use(api_key["id"]):
            await APIKey.objects.filter(pk=api_key["id"]).aupdate(
                last_used_at=timezone.now()
            )

        return SecurityContext(
            user_id=None,
            organisation_id=api_key["organisation_id"],
            membership_id=None,
            role="api_consumer",
            scopes=list(api_key["scopes"] or []),
            is_service=True,
            api_key_id=api_key["id"],
        )


def _expires_at(payload: dict):
    raw = payload.get("exp")
    if raw is None:
        return None

    return datetime.fromtimestamp(int(raw), tz=UTC)


async def _access_token_revoked(jti: str) -> bool:
    from apps.identity.cache import revoked_token_cache

    return await revoked_token_cache.ais_revoked(jti)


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

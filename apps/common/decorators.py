"""Authorization decorators for Django Ninja routes."""

from __future__ import annotations

import functools
import inspect
import logging

from ninja.errors import HttpError

from apps.audit.models import SecurityAuditEvent
from apps.common.security import SecurityContext
from apps.identity.models import OrganisationMembership

logger = logging.getLogger(__name__)


def authorize(
    roles: list[str | OrganisationMembership.Role] | None = None,
    permissions: list[str] | None = None,
    require_mfa: bool = False,
    allow_service_accounts: bool = True,
):
    """Enforce role, permission, MFA, and tenancy constraints on routes."""

    normalized_roles = _normalise_roles(roles)
    required_permissions = permissions or []

    def decorator(view_func):
        signature = inspect.signature(view_func)

        def _request_from_args(args, kwargs):
            bound = signature.bind_partial(*args, **kwargs)
            request = bound.arguments.get("request")
            if request is None and args:
                request = args[0]
            return request

        @functools.wraps(view_func)
        async def async_wrapper(*args, **kwargs):
            request = _request_from_args(args, kwargs)
            await _aenforce_security_context(
                request,
                normalized_roles,
                required_permissions,
                require_mfa,
                allow_service_accounts,
            )
            return await view_func(*args, **kwargs)

        @functools.wraps(view_func)
        def sync_wrapper(*args, **kwargs):
            request = _request_from_args(args, kwargs)
            _enforce_security_context(
                request,
                normalized_roles,
                required_permissions,
                require_mfa,
                allow_service_accounts,
            )
            return view_func(*args, **kwargs)

        wrapper = (
            async_wrapper if inspect.iscoroutinefunction(view_func) else sync_wrapper
        )
        # Preserve the original signature/annotations so Django Ninja can resolve
        # body schemas (wrappers that only expose *args/**kwargs break this).
        wrapper.__signature__ = signature
        wrapper.__annotations__ = dict(getattr(view_func, "__annotations__", {}))
        return wrapper

    return decorator


def _normalise_roles(roles) -> list[str]:
    return [str(r.value if hasattr(r, "value") else r) for r in roles] if roles else []


def enforce_authorize(
    request,
    *,
    roles: list[str | OrganisationMembership.Role] | None = None,
    permissions: list[str] | None = None,
    require_mfa: bool = False,
    allow_service_accounts: bool = True,
) -> SecurityContext:
    """Imperative authz check for sync handlers (Celery-free request paths)."""

    _enforce_security_context(
        request,
        _normalise_roles(roles),
        permissions or [],
        require_mfa,
        allow_service_accounts,
    )
    return getattr(request, "security_context", None) or request.auth


async def aenforce_authorize(
    request,
    *,
    roles: list[str | OrganisationMembership.Role] | None = None,
    permissions: list[str] | None = None,
    require_mfa: bool = False,
    allow_service_accounts: bool = True,
) -> SecurityContext:
    """Imperative authz check for async handlers."""

    await _aenforce_security_context(
        request,
        _normalise_roles(roles),
        permissions or [],
        require_mfa,
        allow_service_accounts,
    )
    return getattr(request, "security_context", None) or request.auth


class _Denied(Exception):
    def __init__(self, status: int, message: str, audit_reason: str | None) -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.audit_reason = audit_reason


def _check_security_context(
    request,
    allowed_roles: list[str],
    required_permissions: list[str],
    require_mfa: bool,
    allow_service_accounts: bool,
) -> SecurityContext:
    context: SecurityContext | None = getattr(request, "security_context", None)
    if context is None:
        auth = getattr(request, "auth", None)
        if isinstance(auth, SecurityContext):
            context = auth
            request.security_context = context

    if not context or not context.organisation_id:
        raise HttpError(401, "Authentication required: Security context not resolved.")

    if context.is_service and not allow_service_accounts:
        raise _Denied(
            403,
            "Forbidden: Human user authorization required.",
            "Service accounts are barred from this operational route.",
        )

    if require_mfa and not context.is_service and not context.mfa_verified:
        raise _Denied(403, "Forbidden: MFA verification required.", None)

    if allowed_roles and (not context.role or context.role not in allowed_roles):
        raise _Denied(
            403,
            "Forbidden: Insufficient role permissions.",
            f"Role '{context.role}' does not satisfy required roles: {allowed_roles}",
        )

    if required_permissions:
        missing = [p for p in required_permissions if p not in context.scopes]
        if missing:
            raise _Denied(
                403,
                f"Forbidden: Missing permissions: {missing}",
                f"Missing required permission scopes: {missing}",
            )
    return context


def _enforce_security_context(request, *checks) -> None:
    try:
        _check_security_context(request, *checks)
    except _Denied as denied:
        if denied.audit_reason:
            _log_authorization_failure(
                request.security_context, request, reason=denied.audit_reason
            )
        raise HttpError(denied.status, denied.message) from None


async def _aenforce_security_context(request, *checks) -> None:
    try:
        _check_security_context(request, *checks)
    except _Denied as denied:
        if denied.audit_reason:
            await _alog_authorization_failure(
                request.security_context, request, reason=denied.audit_reason
            )
        raise HttpError(denied.status, denied.message) from None


def _failure_event_fields(context: SecurityContext, request, reason: str) -> dict:
    return dict(
        organisation_id=context.organisation_id,
        actor_id=context.user_id or "service_account",
        action=SecurityAuditEvent.Action.TENANT_ISOLATION_VIOLATION,
        ip_address=request.META.get("REMOTE_ADDR"),
        user_agent=request.META.get("HTTP_USER_AGENT", ""),
        resource_type="API_ROUTE",
        resource_id=(request.path or "")[:64],
        payload={
            "reason": reason,
            "attempted_path": request.path,
            "method": request.method,
        },
    )


def _log_authorization_failure(context: SecurityContext, request, reason: str):
    try:
        SecurityAuditEvent.objects.create(
            **_failure_event_fields(context, request, reason)
        )
    except Exception:  # noqa: BLE001 - never block the response on audit failure
        logger.exception("authorization_audit_failed")


async def _alog_authorization_failure(context: SecurityContext, request, reason: str):
    try:
        await SecurityAuditEvent.objects.acreate(
            **_failure_event_fields(context, request, reason)
        )
    except Exception:  # noqa: BLE001 - never block the response on audit failure
        logger.exception("authorization_audit_failed")


def require_separation_of_duties(action_entity_id_param: str):
    """Prevent the initiator of a financial action from approving it."""

    def decorator(view_func):
        signature = inspect.signature(view_func)

        @functools.wraps(view_func)
        def wrapper(*args, **kwargs):
            from django.shortcuts import get_object_or_404

            bound = signature.bind_partial(*args, **kwargs)
            request = bound.arguments.get("request") or (args[0] if args else None)
            context: SecurityContext = getattr(
                request, "security_context", None
            ) or request.auth
            action_id = kwargs.get(action_entity_id_param)
            try:
                from apps.approvals.models import FinancialActionRequest
            except ImportError as exc:
                raise HttpError(
                    501,
                    "Approvals module is not installed.",
                ) from exc

            action_request = get_object_or_404(
                FinancialActionRequest,
                id=action_id,
                organisation_id=context.organisation_id,
            )
            if str(action_request.initiated_by_id) == str(context.user_id):
                _log_authorization_failure(
                    context,
                    request,
                    reason=(
                        "Separation of duties violation: "
                        "Initiator cannot approve own request."
                    ),
                )
                raise HttpError(
                    403, "Forbidden: You cannot approve an action you initiated."
                )
            return view_func(*args, **kwargs)

        wrapper.__signature__ = signature
        return wrapper

    return decorator

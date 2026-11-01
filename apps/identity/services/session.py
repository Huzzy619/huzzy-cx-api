"""Login, MFA, refresh, and logout."""

from __future__ import annotations

import logging
import uuid
from datetime import timedelta
from typing import Any

import pyotp
from asgiref.sync import sync_to_async
from django.conf import settings
from django.utils import timezone
from ninja.errors import HttpError

from apps.audit.models import SecurityAuditEvent
from apps.audit.repositories import security_audit_event_repository
from apps.common.base_service import BaseService
from apps.common.permissions import permissions_for_role
from apps.identity.models import OrganisationMembership, User
from apps.identity.repositories import (
    membership_repository,
    revoked_access_token_repository,
    session_token_repository,
    user_repository,
)
from apps.identity.tokens import (
    TokenError,
    decode_access_token,
    generate_refresh_token,
    hash_token,
    issue_access_token,
    refresh_ttl_seconds,
)

logger = logging.getLogger(__name__)

MFA_REQUIRED_ROLES = frozenset(
    {
        OrganisationMembership.Role.OWNER,
        OrganisationMembership.Role.ADMIN,
        OrganisationMembership.Role.FINANCE_APPROVER,
    }
)


def _correlation(request) -> str:
    existing = getattr(request, "correlation_id", None)
    if existing:
        return str(existing)
    headers = getattr(request, "headers", None)
    header = ""
    if headers is not None:
        header = headers.get("X-Correlation-Id", "") or ""
    return header or str(uuid.uuid4())


def _log_access(*, event: str, request, organisation_id, user_id) -> None:
    logger.info(
        "%s correlation_id=%s organisation_id=%s user_id=%s",
        event,
        _correlation(request),
        organisation_id,
        user_id,
    )


def _client_meta(request) -> tuple[str | None, str]:
    return request.META.get("REMOTE_ADDR"), request.META.get("HTTP_USER_AGENT", "")


def _audit(
    *,
    organisation_id,
    actor_id: str,
    action: str,
    request,
    resource_type: str = "",
    resource_id: str = "",
    payload: dict | None = None,
):
    ip, ua = _client_meta(request)
    try:
        security_audit_event_repository.create(
            organisation_id=organisation_id,
            actor_id=actor_id,
            action=action,
            ip_address=ip,
            user_agent=ua,
            resource_type=resource_type,
            resource_id=resource_id,
            payload=payload or {},
        )
    except Exception:  # noqa: BLE001
        pass


def _issue_session(
    *,
    request,
    user: User,
    membership: OrganisationMembership,
    mfa_verified: bool,
) -> tuple[str, str, int]:
    scopes = list(permissions_for_role(membership.role))
    access = issue_access_token(
        subject=str(user.id),
        organisation_id=str(membership.organisation_id),
        role=membership.role,
        membership_id=str(membership.id),
        scopes=scopes,
        is_service=False,
        extra_claims={"mfa_verified": mfa_verified},
    )
    refresh = generate_refresh_token()
    ip, ua = _client_meta(request)
    session_token_repository.create(
        user=user,
        refresh_token_hash=hash_token(refresh),
        ip_address=ip,
        user_agent=ua,
        expires_at=timezone.now() + timedelta(seconds=refresh_ttl_seconds()),
        organisation=membership.organisation,
        membership=membership,
    )
    user.last_login_at = timezone.now()
    user.save(update_fields=["last_login_at"])
    _log_access(
        event="auth.session.issued",
        request=request,
        organisation_id=membership.organisation_id,
        user_id=user.id,
    )
    return access, refresh, int(getattr(settings, "AUTH_ACCESS_TOKEN_TTL_SECONDS", 900))


def begin_mfa_enrollment(user: User) -> str:
    """Store a TOTP secret without enabling MFA until a code is confirmed."""

    if not user.mfa_secret:
        user.mfa_secret = pyotp.random_base32()
        user.mfa_enabled = False
        user.save(update_fields=["mfa_secret", "mfa_enabled"])
    return pyotp.TOTP(user.mfa_secret).provisioning_uri(
        name=user.email,
        issuer_name="Kora CX",
    )


def ensure_mfa_secret(user: User) -> str:
    """Provision a TOTP secret if missing; returns the secret (for enrollment)."""

    if user.mfa_secret:
        return user.mfa_secret
    secret = pyotp.random_base32()
    user.mfa_secret = secret
    user.mfa_enabled = True
    user.save(update_fields=["mfa_secret", "mfa_enabled"])
    return secret


def _mfa_challenge_payload(
    *,
    request,
    user: User,
    membership: OrganisationMembership,
) -> dict:
    enrollment_required = not user.mfa_enabled or not user.mfa_secret
    otpauth_uri = begin_mfa_enrollment(user) if enrollment_required else None
    if enrollment_required:
        _log_access(
            event="auth.mfa.enrollment",
            request=request,
            organisation_id=membership.organisation_id,
            user_id=user.id,
        )
    temp = issue_access_token(
        subject=str(user.id),
        organisation_id=str(membership.organisation_id),
        membership_id=str(membership.id),
        role=membership.role,
        scopes=[],
        ttl_seconds=int(getattr(settings, "AUTH_MFA_TEMP_TOKEN_TTL_SECONDS", 300)),
        extra_claims={"token_kind": "mfa_challenge", "mfa_verified": False},
    )
    return {
        "access_token": "",
        "token_type": "Bearer",
        "expires_in": 0,
        "mfa_required": True,
        "enrollment_required": enrollment_required,
        "otpauth_uri": otpauth_uri,
        "temp_token": temp,
        "refresh_token": None,
    }


def session_or_mfa(request, user: User, membership: OrganisationMembership) -> dict:
    if membership.role in MFA_REQUIRED_ROLES or user.mfa_enabled:
        return _mfa_challenge_payload(request=request, user=user, membership=membership)
    access, refresh, expires_in = _issue_session(
        request=request, user=user, membership=membership, mfa_verified=True
    )
    _audit(
        organisation_id=membership.organisation_id,
        actor_id=str(user.id),
        action=SecurityAuditEvent.Action.LOGIN_SUCCESS,
        request=request,
    )
    return {
        "access_token": access,
        "token_type": "Bearer",
        "expires_in": expires_in,
        "mfa_required": False,
        "enrollment_required": False,
        "otpauth_uri": None,
        "temp_token": None,
        "refresh_token": refresh,
    }


def login_with_password(request, *, email: str, password: str) -> dict:
    user = user_repository.by_email(email)
    if user is None or not user.check_password(password) or not user.is_active:
        if user is not None:
            membership = membership_repository.first_active_for_user(user)
            if membership is not None:
                _audit(
                    organisation_id=membership.organisation_id,
                    actor_id=str(user.id),
                    action=SecurityAuditEvent.Action.LOGIN_FAILURE,
                    request=request,
                    payload={"email": email},
                )
        raise HttpError(401, "Invalid email or password.")

    membership = membership_repository.first_active_for_user(user)
    if membership is None or not membership.organisation.is_active:
        raise HttpError(401, "No active organisation membership.")
    return session_or_mfa(request, user, membership)


def verify_mfa(request, *, temp_token: str, totp_code: str) -> dict:
    try:
        payload = decode_access_token(temp_token)
    except TokenError as exc:
        raise HttpError(401, "Invalid or expired MFA token.") from exc
    if payload.get("token_kind") != "mfa_challenge":
        raise HttpError(401, "Invalid MFA token.")

    user = user_repository.active_by_id(payload.get("sub"))
    if user is None or not user.mfa_secret:
        raise HttpError(401, "Invalid MFA token.")

    totp = pyotp.TOTP(user.mfa_secret)
    if not totp.verify(totp_code, valid_window=1):
        membership = membership_repository.by_id(payload.get("membership_id"))
        if membership is not None:
            _audit(
                organisation_id=membership.organisation_id,
                actor_id=str(user.id),
                action=SecurityAuditEvent.Action.MFA_CHALLENGE_FAILED,
                request=request,
            )
        raise HttpError(401, "Invalid MFA code.")

    membership = membership_repository.active_for_user(
        membership_id=payload.get("membership_id"),
        user=user,
    )
    if membership is None or not membership.organisation.is_active:
        raise HttpError(401, "No active organisation membership.")

    if not user.mfa_enabled:
        user.mfa_enabled = True
        user.save(update_fields=["mfa_enabled"])

    access, refresh, expires_in = _issue_session(
        request=request, user=user, membership=membership, mfa_verified=True
    )
    _audit(
        organisation_id=membership.organisation_id,
        actor_id=str(user.id),
        action=SecurityAuditEvent.Action.LOGIN_SUCCESS,
        request=request,
        payload={"mfa": True},
    )
    return {
        "access_token": access,
        "token_type": "Bearer",
        "expires_in": expires_in,
        "mfa_required": False,
        "enrollment_required": False,
        "otpauth_uri": None,
        "temp_token": None,
        "refresh_token": refresh,
    }


def refresh_session(request, *, refresh_token: str) -> dict:
    if not refresh_token:
        raise HttpError(401, "Refresh token required.")
    session = session_token_repository.live_by_hash(hash_token(refresh_token))
    if session is None or session.expires_at < timezone.now():
        raise HttpError(401, "Invalid or expired refresh token.")
    if not session.user.is_active:
        raise HttpError(401, "User is not active.")

    membership = session.membership
    if membership is None or membership.status != OrganisationMembership.Status.ACTIVE:
        raise HttpError(401, "Membership is not active.")
    if not membership.organisation.is_active:
        raise HttpError(401, "Organisation is not active.")

    session.is_revoked = True
    session.save(update_fields=["is_revoked"])

    access, refresh, expires_in = _issue_session(
        request=request,
        user=session.user,
        membership=membership,
        mfa_verified=True,
    )
    return {
        "access_token": access,
        "token_type": "Bearer",
        "expires_in": expires_in,
        "mfa_required": False,
        "enrollment_required": False,
        "otpauth_uri": None,
        "temp_token": None,
        "refresh_token": refresh,
    }


def logout_user(
    request,
    *,
    user_id: str | None,
    jti: str | None = None,
    expires_at=None,
) -> None:
    if jti and expires_at is not None:
        revoked_access_token_repository.remember(jti=jti, expires_at=expires_at)
    if not user_id:
        return
    session_token_repository.revoke_for_user_id(user_id)
    context = getattr(request, "security_context", None) or getattr(
        request, "auth", None
    )
    org_id = getattr(context, "organisation_id", None)
    if org_id:
        _audit(
            organisation_id=org_id,
            actor_id=str(user_id),
            action=SecurityAuditEvent.Action.SESSION_REVOKED,
            request=request,
            resource_type="UserSessionToken",
            payload={"reason": "logout"},
        )


def load_principal(user_id: str | None) -> User | None:
    if not user_id:
        return None
    return user_repository.profile(user_id)


class LoginService(BaseService):
    def __init__(self, request, *, email: str, password: str):
        self.request = request
        self.email = email
        self.password = password

    async def process(self, *args: Any, **kwargs: Any) -> dict:
        return await sync_to_async(login_with_password)(
            self.request, email=self.email, password=self.password
        )


class VerifyMfaService(BaseService):
    def __init__(self, request, *, temp_token: str, totp_code: str):
        self.request = request
        self.temp_token = temp_token
        self.totp_code = totp_code

    async def process(self, *args: Any, **kwargs: Any) -> dict:
        return await sync_to_async(verify_mfa)(
            self.request, temp_token=self.temp_token, totp_code=self.totp_code
        )


class RefreshSessionService(BaseService):
    def __init__(self, request, *, refresh_token: str):
        self.request = request
        self.refresh_token = refresh_token

    async def process(self, *args: Any, **kwargs: Any) -> dict:
        return await sync_to_async(refresh_session)(
            self.request, refresh_token=self.refresh_token
        )


class LogoutService(BaseService):
    def __init__(
        self,
        request,
        *,
        user_id: str | None,
        jti: str | None = None,
        expires_at=None,
    ):
        self.request = request
        self.user_id = user_id
        self.jti = jti
        self.expires_at = expires_at

    async def process(self, *args: Any, **kwargs: Any) -> None:
        await sync_to_async(logout_user)(
            self.request,
            user_id=self.user_id,
            jti=self.jti,
            expires_at=self.expires_at,
        )


class CurrentPrincipalService(BaseService):
    def __init__(self, user_id: str | None):
        self.user_id = user_id

    async def process(self, *args: Any, **kwargs: Any) -> User | None:
        return await sync_to_async(load_principal)(self.user_id)

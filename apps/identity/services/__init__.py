"""Authentication flows: login, MFA, session refresh and logout."""

from __future__ import annotations

from datetime import timedelta

import pyotp
from django.conf import settings
from django.utils import timezone
from ninja.errors import HttpError

from apps.audit.models import SecurityAuditEvent
from apps.common.permissions import permissions_for_role
from apps.identity.models import OrganisationMembership, User, UserSessionToken
from apps.identity.tokens import (
    TokenError,
    decode_access_token,
    generate_refresh_token,
    hash_token,
    issue_access_token,
    refresh_ttl_seconds,
)

MFA_REQUIRED_ROLES = frozenset(
    {
        OrganisationMembership.Role.OWNER,
        OrganisationMembership.Role.ADMIN,
        OrganisationMembership.Role.SUPERVISOR,
        OrganisationMembership.Role.FINANCE_APPROVER,
    }
)


def _client_meta(request) -> tuple[str | None, str]:
    ip = request.META.get("REMOTE_ADDR")
    ua = request.META.get("HTTP_USER_AGENT", "")
    return ip, ua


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
        SecurityAuditEvent.objects.create(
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


def _active_membership_for_user(user: User) -> OrganisationMembership | None:
    return (
        OrganisationMembership.objects.select_related("organisation")
        .filter(user=user, status=OrganisationMembership.Status.ACTIVE)
        .order_by("created_at")
        .first()
    )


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
    UserSessionToken.objects.create(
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
    return access, refresh, int(getattr(settings, "AUTH_ACCESS_TOKEN_TTL_SECONDS", 900))


def login_with_password(request, *, email: str, password: str) -> dict:
    user = User.objects.filter(email__iexact=email).first()
    if user is None or not user.check_password(password) or not user.is_active:
        # Soft audit without org when unknown user
        if user is not None:
            membership = _active_membership_for_user(user)
            if membership is not None:
                _audit(
                    organisation_id=membership.organisation_id,
                    actor_id=str(user.id),
                    action=SecurityAuditEvent.Action.LOGIN_FAILURE,
                    request=request,
                    payload={"email": email},
                )
        raise HttpError(401, "Invalid email or password.")

    membership = _active_membership_for_user(user)
    if membership is None or not membership.organisation.is_active:
        raise HttpError(401, "No active organisation membership.")

    mfa_required = (
        membership.role in MFA_REQUIRED_ROLES
        or user.mfa_enabled
    )
    if mfa_required:
        if not user.mfa_secret:
            # Privileged roles must have MFA configured; block until enrolled.
            raise HttpError(
                403,
                "MFA is required for this role but has not been configured.",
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
            "temp_token": temp,
            "refresh_token": None,
        }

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
        "temp_token": None,
        "refresh_token": refresh,
    }


def verify_mfa(request, *, temp_token: str, totp_code: str) -> dict:
    try:
        payload = decode_access_token(temp_token)
    except TokenError as exc:
        raise HttpError(401, "Invalid or expired MFA token.") from exc
    if payload.get("token_kind") != "mfa_challenge":
        raise HttpError(401, "Invalid MFA token.")

    user = User.objects.filter(id=payload.get("sub"), is_active=True).first()
    if user is None or not user.mfa_secret:
        raise HttpError(401, "Invalid MFA token.")

    totp = pyotp.TOTP(user.mfa_secret)
    if not totp.verify(totp_code, valid_window=1):
        membership_id = payload.get("membership_id")
        membership = OrganisationMembership.objects.filter(id=membership_id).first()
        if membership is not None:
            _audit(
                organisation_id=membership.organisation_id,
                actor_id=str(user.id),
                action=SecurityAuditEvent.Action.MFA_CHALLENGE_FAILED,
                request=request,
            )
        raise HttpError(401, "Invalid MFA code.")

    membership = (
        OrganisationMembership.objects.select_related("organisation")
        .filter(
            id=payload.get("membership_id"),
            user=user,
            status=OrganisationMembership.Status.ACTIVE,
        )
        .first()
    )
    if membership is None or not membership.organisation.is_active:
        raise HttpError(401, "No active organisation membership.")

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
        "temp_token": None,
        "refresh_token": refresh,
    }


def refresh_session(request, *, refresh_token: str) -> dict:
    if not refresh_token:
        raise HttpError(401, "Refresh token required.")
    token_hash = hash_token(refresh_token)
    session = (
        UserSessionToken.objects.select_related(
            "user", "membership", "organisation", "membership__organisation"
        )
        .filter(refresh_token_hash=token_hash, is_revoked=False)
        .first()
    )
    if session is None or session.expires_at < timezone.now():
        raise HttpError(401, "Invalid or expired refresh token.")
    if not session.user.is_active:
        raise HttpError(401, "User is not active.")

    membership = session.membership
    if membership is None or membership.status != OrganisationMembership.Status.ACTIVE:
        raise HttpError(401, "Membership is not active.")
    if not membership.organisation.is_active:
        raise HttpError(401, "Organisation is not active.")

    # Rotate refresh token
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
        "temp_token": None,
        "refresh_token": refresh,
    }


def logout_user(request, *, user_id: str | None) -> None:
    if not user_id:
        return
    UserSessionToken.objects.filter(user_id=user_id, is_revoked=False).update(
        is_revoked=True
    )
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


def ensure_mfa_secret(user: User) -> str:
    """Provision a TOTP secret if missing; returns the secret (for enrollment)."""
    if user.mfa_secret:
        return user.mfa_secret
    secret = pyotp.random_base32()
    user.mfa_secret = secret
    user.mfa_enabled = True
    user.save(update_fields=["mfa_secret", "mfa_enabled"])
    return secret

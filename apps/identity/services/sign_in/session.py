"""Login, MFA, refresh, and logout."""

import logging
from typing import Any

from django.conf import settings
from django.utils import timezone
from ninja.errors import HttpError

from apps.audit.models import SecurityAuditEvent
from apps.audit.services.security import record_security_event
from apps.common.base_service import BaseService
from apps.common.cache import cache
from apps.common.db import atomic_core
from apps.common.exceptions import ValidationError
from apps.common.request_meta import RequestMeta, request_meta
from apps.identity.models import (
    DeviceSession,
    MfaFactor,
    OneTimeCode,
    OrganisationMembership,
    User,
    UserSessionToken,
)
from apps.identity.repositories import (
    membership_repository,
    revoked_access_token_repository,
    session_token_repository,
    user_repository,
)
from apps.identity.services.devices.sessions import (
    IssuedSession,
    build_session,
    new_device_session,
    refresh_expiry,
    resolve_device,
    revoke_device_family,
    touch_device,
)
from apps.identity.services.events import emit_user_event
from apps.identity.services.factors import mfa
from apps.identity.services.factors import otp as otp_service
from apps.identity.services.sign_in.limits import password_matches
from apps.identity.tokens import (
    TokenError,
    decode_access_token,
    hash_token,
    issue_access_token,
)

logger = logging.getLogger(__name__)

CODE_METHODS = {
    MfaFactor.Kind.EMAIL: OneTimeCode.Channel.EMAIL,
    MfaFactor.Kind.SMS: OneTimeCode.Channel.SMS,
}


def log_access(*, event: str, meta: RequestMeta, organisation_id, user_id) -> None:
    logger.info(
        "%s correlation_id=%s organisation_id=%s user_id=%s",
        event,
        meta.correlation_id,
        organisation_id,
        user_id,
    )


async def _is_new_device(meta: RequestMeta, user: User) -> bool:
    if user.last_login_at is None:
        return False
    return not await UserSessionToken.objects.filter(
        user=user, ip_address=meta.ip, user_agent=meta.user_agent
    ).aexists()


@atomic_core
def _create_session(
    meta: RequestMeta,
    *,
    user: User,
    membership: OrganisationMembership,
    mfa_verified: bool,
) -> IssuedSession:
    return new_device_session(
        meta, user=user, membership=membership, mfa_verified=mfa_verified
    )


async def _issue_session(
    *,
    meta: RequestMeta,
    user: User,
    membership: OrganisationMembership,
    mfa_verified: bool,
) -> IssuedSession:
    issued = await _create_session(
        meta, user=user, membership=membership, mfa_verified=mfa_verified
    )
    user.last_login_at = timezone.now()
    await user.asave(update_fields=["last_login_at"])

    log_access(
        event="auth.session.issued",
        meta=meta,
        organisation_id=membership.organisation_id,
        user_id=user.id,
    )

    return issued


async def tokens_payload(
    *,
    access: str,
    refresh: str,
    expires_in: int,
    user: User | None = None,
    refresh_expires_in: int | None = None,
) -> dict:
    return {
        "access_token": access,
        "token_type": "Bearer",
        "expires_in": expires_in,
        "mfa_required": False,
        "temp_token": None,
        "refresh_token": refresh,
        "refresh_expires_in": refresh_expires_in,
        "mfa_setup_prompt": await mfa.mfa_setup_prompt(user) if user else False,
        "email_verified": bool(user and user.email_verified_at),
    }


async def _login_session(
    meta: RequestMeta,
    user: User,
    membership: OrganisationMembership,
    *,
    via_mfa: bool,
) -> dict:
    new_device = await _is_new_device(meta, user)
    signed_in_before = user.last_login_at is not None
    issued = await _issue_session(
        meta=meta, user=user, membership=membership, mfa_verified=True
    )
    # A phone install signing in for the first time is always a new device.
    if issued.device_created and meta.client.is_mobile:
        new_device = signed_in_before

    await record_security_event(
        organisation_id=membership.organisation_id,
        actor_id=str(user.id),
        action=SecurityAuditEvent.Action.LOGIN_SUCCESS,
        meta=meta,
        payload={"mfa": True} if via_mfa else None,
    )

    if new_device:
        await emit_user_event(
            user,
            "auth.new_login",
            {
                "organisation_name": membership.organisation.name,
                "device_name": issued.row["device_session"].name,
            },
            organisation_id=membership.organisation_id,
            meta=meta,
        )

    payload = await tokens_payload(
        access=issued.access,
        refresh=issued.refresh,
        expires_in=issued.expires_in,
        user=user,
        refresh_expires_in=issued.refresh_expires_in,
    )
    if payload["mfa_setup_prompt"]:
        await mfa.mark_prompt_shown(user)

    return payload


async def _mfa_challenge_payload(
    *,
    meta: RequestMeta,
    user: User,
    membership: OrganisationMembership,
) -> dict:
    temp = issue_access_token(
        subject=str(user.id),
        organisation_id=str(membership.organisation_id),
        membership_id=str(membership.id),
        role=membership.role,
        scopes=[],
        ttl_seconds=int(getattr(settings, "AUTH_MFA_TEMP_TOKEN_TTL_SECONDS", 300)),
        extra_claims={"token_kind": "mfa_challenge", "mfa_verified": False},
    )

    log_access(
        event="auth.mfa.challenge",
        meta=meta,
        organisation_id=membership.organisation_id,
        user_id=user.id,
    )

    return {
        "access_token": "",
        "token_type": "Bearer",
        "expires_in": 0,
        "mfa_required": True,
        "temp_token": temp,
        "refresh_token": None,
        "mfa_setup_prompt": False,
        **await mfa.challenge_methods(user),
    }


async def session_or_mfa(
    meta: RequestMeta, user: User, membership: OrganisationMembership
) -> dict:
    """``membership`` must have ``organisation`` loaded."""

    if await mfa.has_confirmed_factor(user):
        return await _mfa_challenge_payload(meta=meta, user=user, membership=membership)
    return await _login_session(meta, user, membership, via_mfa=False)


async def login_with_password(meta: RequestMeta, *, email: str, password: str) -> dict:
    user = await user_repository.aby_email(email)
    matches = await password_matches(meta, email=email, user=user, password=password)
    if user is None or not matches or not user.is_active:
        if user is not None:
            membership = await membership_repository.afirst_active_for_user(user)
            if membership is not None:
                await record_security_event(
                    organisation_id=membership.organisation_id,
                    actor_id=str(user.id),
                    action=SecurityAuditEvent.Action.LOGIN_FAILURE,
                    meta=meta,
                    payload={"email": email},
                )

        raise HttpError(401, "Invalid email or password.")

    membership = await membership_repository.afirst_active_for_user(user)
    if membership is None or not membership.organisation.is_active:
        raise HttpError(401, "No active organisation membership.")

    return await session_or_mfa(meta, user, membership)


# --- Login challenge ---------------------------------------------------------


async def _challenge(temp_token: str) -> tuple[User, dict]:
    try:
        payload = decode_access_token(temp_token)
    except TokenError as exc:
        raise HttpError(401, "Invalid or expired MFA token.") from exc

    if payload.get("token_kind") != "mfa_challenge":
        raise HttpError(401, "Invalid MFA token.")
    if await cache.aget(f"mfa-temp-used:{payload.get('jti')}"):
        raise HttpError(401, "Invalid or expired MFA token.")

    user = await user_repository.aactive_by_id(payload.get("sub"))
    if user is None:
        raise HttpError(401, "Invalid MFA token.")

    return user, payload


async def _challenge_failed(
    meta: RequestMeta, user: User, payload: dict, method: str
) -> None:
    membership = await membership_repository.aby_id(payload.get("membership_id"))
    if membership is not None:
        await record_security_event(
            organisation_id=membership.organisation_id,
            actor_id=str(user.id),
            action=SecurityAuditEvent.Action.MFA_CHALLENGE_FAILED,
            meta=meta,
            payload={"method": method},
        )


async def _has_method(user: User, method: str) -> bool:
    return await MfaFactor.objects.filter(
        user=user, kind=method, confirmed_at__isnull=False
    ).aexists()


async def _complete_challenge(meta: RequestMeta, user: User, payload: dict) -> dict:
    membership = await membership_repository.aactive_for_user(
        membership_id=payload.get("membership_id"),
        user=user,
    )
    if membership is None or not membership.organisation.is_active:
        raise HttpError(401, "No active organisation membership.")

    ttl = int(getattr(settings, "AUTH_MFA_TEMP_TOKEN_TTL_SECONDS", 300))
    if not await cache.aadd(f"mfa-temp-used:{payload.get('jti')}", 1, timeout=ttl):
        raise HttpError(401, "Invalid or expired MFA token.")

    return await _login_session(meta, user, membership, via_mfa=True)


async def send_mfa_code(meta: RequestMeta, *, temp_token: str, method: str) -> dict:
    """Send the second-step code by email or text.

    Only to a contact the person confirmed earlier, never to one in the request.
    """

    user, _ = await _challenge(temp_token)
    kind: MfaFactor.Kind | None

    try:
        kind = MfaFactor.Kind(method)
    except ValueError:
        kind = None

    channel = CODE_METHODS.get(kind) if kind is not None else None
    if channel is None or not await _has_method(user, method):
        raise HttpError(400, "That sign-in method isn't set up.")

    destination = user.email

    if method == MfaFactor.Kind.SMS:
        factor = await MfaFactor.objects.filter(
            user=user, kind=method, confirmed_at__isnull=False
        ).afirst()
        destination = factor.destination if factor else ""

    await otp_service.send_otp(
        user,
        OneTimeCode.Purpose.LOGIN,
        channel,
        ip=meta.ip,
        user_agent=meta.user_agent,
        destination=destination,
        method=method,
    )

    masked = (
        otp_service.mask_phone(destination)
        if method == MfaFactor.Kind.SMS
        else otp_service.mask_email(destination)
    )

    return {
        "sent": True,
        "method": method,
        "destination": masked,
        "resend_in": int(getattr(settings, "OTP_RESEND_COOLDOWN_SECONDS", 30)),
    }


async def verify_mfa(
    request,
    *,
    temp_token: str,
    code: str = "",
    method: str | None = None,
    totp_code: str | None = None,
) -> dict:
    """Check the second step and finish signing in.

    Attempts are limited by person and address before any code is checked. With no
    method given, the person's default is used. Authenticator codes are tried
    against every app they set up. Passkeys have their own endpoints.
    """

    user, payload = await _challenge(temp_token)
    meta = request_meta(request)
    await mfa.throttle_attempt(user, meta.ip, "login")
    code = (code or totp_code or "").strip()
    method = method or (MfaFactor.Kind.TOTP if totp_code else None)
    method = method or (await mfa.challenge_methods(user))["default_method"]
    if not method or not await _has_method(user, method):
        raise HttpError(400, "That sign-in method isn't set up.")

    accepted = False

    if method == MfaFactor.Kind.TOTP:
        async for factor in MfaFactor.objects.filter(
            user=user, kind=MfaFactor.Kind.TOTP, confirmed_at__isnull=False
        ):
            if await mfa.verify_totp_code(factor, code):
                accepted = True
                break
    elif method in CODE_METHODS:
        kind = MfaFactor.Kind(method)
        try:
            await otp_service.verify_otp(
                user,
                OneTimeCode.Purpose.LOGIN,
                code,
                ip=meta.ip,
                channel=CODE_METHODS[kind],
            )

            accepted = True
            await MfaFactor.objects.filter(
                user=user, kind=method, confirmed_at__isnull=False
            ).aupdate(last_used_at=timezone.now())
        except ValidationError:
            accepted = False
    else:
        raise HttpError(400, "Use the passkey endpoints for passkey sign-in.")

    if not accepted:
        await _challenge_failed(meta, user, payload, method)
        raise HttpError(401, "Invalid MFA code.")

    return await _complete_challenge(meta, user, payload)


async def passkey_login_options(*, temp_token: str) -> dict:
    user, _ = await _challenge(temp_token)
    if not await _has_method(user, MfaFactor.Kind.PASSKEY):
        raise HttpError(400, "That sign-in method isn't set up.")

    from apps.identity.services.factors import passkeys

    return await passkeys.authentication_options(user)


async def passkey_login_verify(request, *, temp_token: str, credential: dict) -> dict:
    from apps.identity.services.factors import passkeys

    user, payload = await _challenge(temp_token)
    meta = request_meta(request)
    await mfa.throttle_attempt(user, meta.ip, "login")

    try:
        await passkeys.authenticate(user, credential)
    except ValidationError as exc:
        await _challenge_failed(meta, user, payload, MfaFactor.Kind.PASSKEY)
        raise HttpError(401, exc.message) from exc

    return await _complete_challenge(meta, user, payload)


# --- Refresh and logout ------------------------------------------------------


class _DeviceMismatch(Exception):
    def __init__(self, device: DeviceSession):
        self.device = device


class _DeviceExpired(Exception):
    """The phone's session reached its age limit and was signed out."""


@atomic_core
def _rotate_refresh(
    meta: RequestMeta, token_hash: str, device_id: str | None = None
) -> tuple[User, IssuedSession] | _DeviceMismatch | _DeviceExpired:
    """Revoke the presented refresh token and issue its replacement.

    The row lock makes a replayed token lose to the request that rotated it.
    A phone's token presented without that phone's install id revokes the
    whole device (theft signal, MOB-SEC-03), as does a phone session past its
    age limit. Both are returned, not raised, so the revocation commits; the
    caller turns them into a 401.
    """

    session = session_token_repository.lock_live_by_hash(token_hash)
    if session is None or session.expires_at < timezone.now():
        raise HttpError(401, "Invalid or expired refresh token.")

    user = session.user
    if not user.is_active:
        raise HttpError(401, "User is not active.")

    membership = session.membership
    if membership is None or membership.status != OrganisationMembership.Status.ACTIVE:
        raise HttpError(401, "Membership is not active.")
    if not membership.organisation.is_active:
        raise HttpError(401, "Organisation is not active.")

    device = session.device_session
    if device is not None and device.revoked_at is not None:
        raise HttpError(401, "This device has been signed out.")

    if device is not None and device.kind == DeviceSession.Kind.MOBILE:
        if not device_id or device_id != device.device_id:
            revoke_device_family(device)
            return _DeviceMismatch(device)
        if refresh_expiry(device) <= timezone.now():
            revoke_device_family(device)
            return _DeviceExpired()

    session.is_revoked = True
    session.save(update_fields=["is_revoked"])

    if device is None:
        # Issued before device sessions existed: adopt it into a new device row.
        device, _ = resolve_device(
            meta, user=user, organisation_id=membership.organisation_id
        )
    else:
        touch_device(device, meta, organisation_id=membership.organisation_id)

    issued = build_session(
        meta=meta,
        user=user,
        membership=membership,
        mfa_verified=True,
        device=device,
    )

    UserSessionToken.objects.create(**issued.row)
    user.last_login_at = timezone.now()
    user.save(update_fields=["last_login_at"])

    return user, issued


async def refresh_session(
    request, *, refresh_token: str, device_id: str | None = None
) -> dict:
    if not refresh_token:
        raise HttpError(401, "Refresh token required.")

    meta = request_meta(request)
    result = await _rotate_refresh(meta, hash_token(refresh_token), device_id)
    if isinstance(result, _DeviceMismatch):
        device = result.device
        logger.warning(
            "auth.refresh.device_mismatch user_id=%s device_session_id=%s",
            device.user_id,
            device.id,
        )

        if device.organisation_id:
            await record_security_event(
                organisation_id=device.organisation_id,
                actor_id=str(device.user_id),
                action=SecurityAuditEvent.Action.SESSION_REVOKED,
                meta=meta,
                resource_type="DeviceSession",
                resource_id=str(device.id),
                payload={"reason": "device_mismatch"},
            )

        raise HttpError(401, "Invalid or expired refresh token.")

    if isinstance(result, _DeviceExpired):
        raise HttpError(401, "Sign in again on this device.")

    user, issued = result
    log_access(
        event="auth.session.issued",
        meta=meta,
        organisation_id=issued.row["organisation_id"],
        user_id=user.id,
    )

    return await tokens_payload(
        access=issued.access,
        refresh=issued.refresh,
        expires_in=issued.expires_in,
        user=user,
        refresh_expires_in=issued.refresh_expires_in,
    )


@atomic_core
def _revoke_device_of_token(user_id: str, token_hash: str) -> bool:
    token = (
        UserSessionToken.objects.select_related("device_session")
        .filter(user_id=user_id, refresh_token_hash=token_hash)
        .first()
    )
    if token is None or token.device_session is None:
        return False

    revoke_device_family(token.device_session)
    return True


async def logout_user(
    request,
    *,
    user_id: str | None,
    jti: str | None = None,
    expires_at=None,
    refresh_token: str | None = None,
) -> None:
    """Sign out. With the device's refresh token (cookie or body) only that device
    is signed out; without one, every session of the user is revoked."""

    if jti and expires_at is not None:
        await revoked_access_token_repository.aremember(jti=jti, expires_at=expires_at)
    if not user_id:
        return

    device_only = bool(refresh_token) and await _revoke_device_of_token(
        user_id, hash_token(refresh_token)
    )
    if not device_only:
        await session_token_repository.arevoke_for_user_id(user_id)

    context = getattr(request, "security_context", None) or getattr(
        request, "auth", None
    )
    org_id = getattr(context, "organisation_id", None)
    if org_id:
        await record_security_event(
            organisation_id=org_id,
            actor_id=str(user_id),
            action=SecurityAuditEvent.Action.SESSION_REVOKED,
            meta=request_meta(request),
            resource_type="UserSessionToken",
            payload={"reason": "logout", "scope": "device" if device_only else "all"},
        )


async def load_principal(user_id: str | None) -> User | None:
    if not user_id:
        return None
    return await user_repository.aby_id(user_id)


class LoginService(BaseService):
    def __init__(self, request, *, email: str, password: str):
        self.request = request
        self.email = email
        self.password = password

    async def process(self, *args: Any, **kwargs: Any) -> dict:
        return await login_with_password(
            request_meta(self.request),
            email=self.email,
            password=self.password,
        )


class SendMfaCodeService(BaseService):
    def __init__(self, request, *, temp_token: str, method: str):
        self.request = request
        self.temp_token = temp_token
        self.method = method

    async def process(self, *args: Any, **kwargs: Any) -> dict:
        return await send_mfa_code(
            request_meta(self.request),
            temp_token=self.temp_token,
            method=self.method,
        )


class VerifyMfaService(BaseService):
    def __init__(
        self,
        request,
        *,
        temp_token: str,
        code: str = "",
        method: str | None = None,
        totp_code: str | None = None,
    ):
        self.request = request
        self.temp_token = temp_token
        self.code = code
        self.method = method
        self.totp_code = totp_code

    async def process(self, *args: Any, **kwargs: Any) -> dict:
        return await verify_mfa(
            self.request,
            temp_token=self.temp_token,
            code=self.code,
            method=self.method,
            totp_code=self.totp_code,
        )


class RefreshSessionService(BaseService):
    def __init__(self, request, *, refresh_token: str, device_id: str | None = None):
        self.request = request
        self.refresh_token = refresh_token
        self.device_id = device_id

    async def process(self, *args: Any, **kwargs: Any) -> dict:
        return await refresh_session(
            self.request, refresh_token=self.refresh_token, device_id=self.device_id
        )


class LogoutService(BaseService):
    def __init__(
        self,
        request,
        *,
        user_id: str | None,
        jti: str | None = None,
        expires_at=None,
        refresh_token: str | None = None,
    ):
        self.request = request
        self.user_id = user_id
        self.jti = jti
        self.expires_at = expires_at
        self.refresh_token = refresh_token

    async def process(self, *args: Any, **kwargs: Any) -> None:
        await logout_user(
            self.request,
            user_id=self.user_id,
            jti=self.jti,
            expires_at=self.expires_at,
            refresh_token=self.refresh_token,
        )


class CurrentPrincipalService(BaseService):
    def __init__(self, user_id: str | None):
        self.user_id = user_id

    async def process(self, *args: Any, **kwargs: Any) -> User | None:
        return await load_principal(self.user_id)

"""Login, MFA, refresh, and logout."""

import logging
import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from django.conf import settings
from django.utils import timezone
from ninja.errors import HttpError

from apps.audit.models import SecurityAuditEvent
from apps.audit.repositories import security_audit_event_repository
from apps.common.base_service import BaseService
from apps.common.cache import cache
from apps.common.client import (
    ClientInfo,
    client_for,
    device_id_for,
    device_name_for,
)
from apps.common.db import atomic_core
from apps.common.exceptions import ValidationError
from apps.common.permissions import permissions_for_role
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
from apps.identity.services import mfa
from apps.identity.services import otp as otp_service
from apps.identity.services.events import emit_user_event
from apps.identity.tokens import (
    TokenError,
    decode_access_token,
    generate_refresh_token,
    hash_token,
    issue_access_token,
    refresh_ttl_seconds,
)

logger = logging.getLogger(__name__)

CODE_METHODS = {
    MfaFactor.Kind.EMAIL: OneTimeCode.Channel.EMAIL,
    MfaFactor.Kind.SMS: OneTimeCode.Channel.SMS,
}


@dataclass(frozen=True)
class DeviceMeta:
    """What the caller says about its device (mobile only; web is a browser)."""

    client: ClientInfo
    device_id: str | None = None
    name: str = ""

    @property
    def kind(self) -> str:
        return (
            DeviceSession.Kind.MOBILE
            if self.client.is_mobile
            else DeviceSession.Kind.WEB
        )

    @property
    def platform(self) -> str:
        return (
            self.client.platform
            if self.client.is_mobile and self.client.platform
            else "web"
        )


def device_meta(request) -> DeviceMeta:
    if isinstance(request, ClientRequestMeta):
        return request.device
    return DeviceMeta(
        client=client_for(request),
        device_id=device_id_for(request),
        name=device_name_for(request),
    )


@dataclass(frozen=True)
class ClientRequestMeta:
    """Explicit client metadata for domain helpers (no live HttpRequest)."""

    ip: str | None
    user_agent: str
    correlation_id: str
    device: DeviceMeta = DeviceMeta(client=ClientInfo(kind="web"))

    @property
    def META(self) -> dict[str, str | None]:
        return {
            "REMOTE_ADDR": self.ip,
            "HTTP_USER_AGENT": self.user_agent,
        }


def client_request_meta(request) -> ClientRequestMeta:
    """Extract correlation/IP/UA from a Django/Ninja request for services."""

    return ClientRequestMeta(
        ip=request.META.get("REMOTE_ADDR"),
        user_agent=request.META.get("HTTP_USER_AGENT", "") or "",
        correlation_id=_correlation(request),
        device=device_meta(request),
    )


def _correlation(request) -> str:
    if isinstance(request, ClientRequestMeta):
        return request.correlation_id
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
    if isinstance(request, ClientRequestMeta):
        return request.ip, request.user_agent
    return request.META.get("REMOTE_ADDR"), request.META.get("HTTP_USER_AGENT", "")


async def _audit(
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
        await security_audit_event_repository.acreate(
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
        logger.warning("security audit write failed action=%s", action, exc_info=True)


async def _is_new_device(request, user: User) -> bool:
    if user.last_login_at is None:
        return False
    ip, ua = _client_meta(request)
    return not await UserSessionToken.objects.filter(
        user=user, ip_address=ip, user_agent=ua
    ).aexists()


@dataclass(frozen=True)
class _IssuedSession:
    access: str
    refresh: str
    expires_in: int
    row: dict
    refresh_expires_in: int = 0
    device_created: bool = False


def _short_user_agent(user_agent: str) -> str:
    """A readable browser label for the devices list ("Chrome on macOS")."""

    ua = user_agent or ""
    browser = next(
        (
            name
            for token, name in (
                ("Edg/", "Edge"),
                ("Firefox/", "Firefox"),
                ("Chrome/", "Chrome"),
                ("Safari/", "Safari"),
            )
            if token in ua
        ),
        "Browser",
    )
    system = next(
        (
            name
            for token, name in (
                ("iPhone", "iPhone"),
                ("iPad", "iPad"),
                ("Android", "Android"),
                ("Mac OS X", "macOS"),
                ("Windows", "Windows"),
                ("Linux", "Linux"),
            )
            if token in ua
        ),
        "",
    )
    return f"{browser} on {system}" if system else browser


def resolve_device(
    request, *, user: User, organisation_id
) -> tuple[DeviceSession, bool]:
    """The device session for this sign-in (sync; call inside a transaction).

    A phone reuses its live row (matched on the app's install id) so that
    switching organisation or changing the password keeps one device. A browser
    gets a new row per sign-in. Returns ``(device, created)``.
    """

    meta = device_meta(request)
    ip, ua = _client_meta(request)
    now = timezone.now()
    if meta.kind == DeviceSession.Kind.MOBILE and meta.device_id:
        device = (
            DeviceSession.objects.select_for_update()
            .filter(
                user=user,
                device_id=meta.device_id,
                kind=DeviceSession.Kind.MOBILE,
                revoked_at__isnull=True,
            )
            .order_by("-created_at")
            .first()
        )
        if device is not None:
            device.organisation_id = organisation_id
            device.app_version = meta.client.version or device.app_version
            device.name = meta.name or device.name
            device.ip_address = ip
            device.user_agent = ua
            device.last_seen_at = now
            device.save(
                update_fields=[
                    "organisation",
                    "app_version",
                    "name",
                    "ip_address",
                    "user_agent",
                    "last_seen_at",
                    "updated_at",
                ]
            )
            return device, False
    device = DeviceSession.objects.create(
        user=user,
        organisation_id=organisation_id,
        kind=meta.kind,
        platform=meta.platform,
        device_id=meta.device_id or uuid.uuid4().hex,
        name=meta.name or _short_user_agent(ua),
        app_version=meta.client.version or "",
        user_agent=ua,
        ip_address=ip,
        last_seen_at=now,
    )
    return device, True


def refresh_expiry(device: DeviceSession):
    """Web: the refresh TTL. Mobile: 30 days sliding, capped 90 days after sign-in."""

    now = timezone.now()
    if device.kind == DeviceSession.Kind.MOBILE:
        sliding = now + timedelta(
            seconds=int(
                getattr(settings, "AUTH_MOBILE_REFRESH_TOKEN_TTL_SECONDS", 30 * 86400)
            )
        )
        absolute = (device.created_at or now) + timedelta(
            seconds=int(
                getattr(settings, "AUTH_MOBILE_SESSION_MAX_AGE_SECONDS", 90 * 86400)
            )
        )
        return min(sliding, absolute)
    return now + timedelta(seconds=refresh_ttl_seconds())


def _new_session(
    *,
    request,
    user: User,
    membership: OrganisationMembership,
    mfa_verified: bool,
    device: DeviceSession,
    device_created: bool = False,
) -> _IssuedSession:
    access = issue_access_token(
        subject=str(user.id),
        organisation_id=str(membership.organisation_id),
        role=membership.role,
        membership_id=str(membership.id),
        scopes=list(permissions_for_role(membership.role)),
        is_service=False,
        extra_claims={"mfa_verified": mfa_verified, "dvc": str(device.id)},
    )
    refresh = generate_refresh_token()
    ip, ua = _client_meta(request)
    expires_at = refresh_expiry(device)
    row = {
        "user": user,
        "refresh_token_hash": hash_token(refresh),
        "ip_address": ip,
        "user_agent": ua,
        "expires_at": expires_at,
        "organisation_id": membership.organisation_id,
        "membership": membership,
        "device_session": device,
    }
    expires_in = int(getattr(settings, "AUTH_ACCESS_TOKEN_TTL_SECONDS", 900))
    return _IssuedSession(
        access=access,
        refresh=refresh,
        expires_in=expires_in,
        row=row,
        refresh_expires_in=max(0, int((expires_at - timezone.now()).total_seconds())),
        device_created=device_created,
    )


def new_device_session(
    request, *, user: User, membership: OrganisationMembership, mfa_verified: bool
) -> _IssuedSession:
    """Resolve the device and store its new refresh token (sync, in a transaction)."""

    device, created = resolve_device(
        request, user=user, organisation_id=membership.organisation_id
    )
    issued = _new_session(
        request=request,
        user=user,
        membership=membership,
        mfa_verified=mfa_verified,
        device=device,
        device_created=created,
    )
    UserSessionToken.objects.create(**issued.row)
    return issued


@atomic_core
def _create_session(
    request, *, user: User, membership: OrganisationMembership, mfa_verified: bool
) -> _IssuedSession:
    return new_device_session(
        request, user=user, membership=membership, mfa_verified=mfa_verified
    )


async def _issue_session(
    *,
    request,
    user: User,
    membership: OrganisationMembership,
    mfa_verified: bool,
) -> _IssuedSession:
    issued = await _create_session(
        request, user=user, membership=membership, mfa_verified=mfa_verified
    )
    user.last_login_at = timezone.now()
    await user.asave(update_fields=["last_login_at"])
    _log_access(
        event="auth.session.issued",
        request=request,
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
    request, user: User, membership: OrganisationMembership, *, via_mfa: bool
) -> dict:
    new_device = await _is_new_device(request, user)
    signed_in_before = user.last_login_at is not None
    issued = await _issue_session(
        request=request, user=user, membership=membership, mfa_verified=True
    )
    # A phone install signing in for the first time is always a new device.
    if issued.device_created and device_meta(request).kind == DeviceSession.Kind.MOBILE:
        new_device = signed_in_before
    await _audit(
        organisation_id=membership.organisation_id,
        actor_id=str(user.id),
        action=SecurityAuditEvent.Action.LOGIN_SUCCESS,
        request=request,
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
            request=request,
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
    request,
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
    _log_access(
        event="auth.mfa.challenge",
        request=request,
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
    request, user: User, membership: OrganisationMembership
) -> dict:
    """``membership`` must have ``organisation`` loaded."""

    if await mfa.has_confirmed_factor(user):
        return await _mfa_challenge_payload(
            request=request, user=user, membership=membership
        )
    return await _login_session(request, user, membership, via_mfa=False)


async def login_with_password(
    meta: ClientRequestMeta, *, email: str, password: str
) -> dict:
    user = await user_repository.aby_email(email)
    if user is None or not await user.acheck_password(password) or not user.is_active:
        if user is not None:
            membership = await membership_repository.afirst_active_for_user(user)
            if membership is not None:
                await _audit(
                    organisation_id=membership.organisation_id,
                    actor_id=str(user.id),
                    action=SecurityAuditEvent.Action.LOGIN_FAILURE,
                    request=meta,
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


async def _challenge_failed(request, user: User, payload: dict, method: str) -> None:
    membership = await membership_repository.aby_id(payload.get("membership_id"))
    if membership is not None:
        await _audit(
            organisation_id=membership.organisation_id,
            actor_id=str(user.id),
            action=SecurityAuditEvent.Action.MFA_CHALLENGE_FAILED,
            request=request,
            payload={"method": method},
        )


async def _has_method(user: User, method: str) -> bool:
    return await MfaFactor.objects.filter(
        user=user, kind=method, confirmed_at__isnull=False
    ).aexists()


async def _complete_challenge(request, user: User, payload: dict) -> dict:
    membership = await membership_repository.aactive_for_user(
        membership_id=payload.get("membership_id"),
        user=user,
    )
    if membership is None or not membership.organisation.is_active:
        raise HttpError(401, "No active organisation membership.")
    ttl = int(getattr(settings, "AUTH_MFA_TEMP_TOKEN_TTL_SECONDS", 300))
    if not await cache.aadd(f"mfa-temp-used:{payload.get('jti')}", 1, timeout=ttl):
        raise HttpError(401, "Invalid or expired MFA token.")
    return await _login_session(request, user, membership, via_mfa=True)


async def send_mfa_code(
    meta: ClientRequestMeta, *, temp_token: str, method: str
) -> dict:
    user, _ = await _challenge(temp_token)
    kind: MfaFactor.Kind | None
    try:
        kind = MfaFactor.Kind(method)
    except ValueError:
        kind = None
    channel = CODE_METHODS.get(kind) if kind is not None else None
    if channel is None or not await _has_method(user, method):
        raise HttpError(400, "That sign-in method isn't set up.")
    ip, ua = _client_meta(meta)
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
        ip=ip,
        user_agent=ua,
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
    user, payload = await _challenge(temp_token)
    ip, _ = _client_meta(request)
    await mfa.throttle_attempt(user, ip, "login")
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
                ip=ip,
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
        await _challenge_failed(request, user, payload, method)
        raise HttpError(401, "Invalid MFA code.")
    return await _complete_challenge(request, user, payload)


async def passkey_login_options(*, temp_token: str) -> dict:
    user, _ = await _challenge(temp_token)
    if not await _has_method(user, MfaFactor.Kind.PASSKEY):
        raise HttpError(400, "That sign-in method isn't set up.")
    from apps.identity.services import passkeys

    return await passkeys.authentication_options(user)


async def passkey_login_verify(request, *, temp_token: str, credential: dict) -> dict:
    from apps.identity.services import passkeys

    user, payload = await _challenge(temp_token)
    ip, _ = _client_meta(request)
    await mfa.throttle_attempt(user, ip, "login")
    try:
        await passkeys.authenticate(user, credential)
    except ValidationError as exc:
        await _challenge_failed(request, user, payload, MfaFactor.Kind.PASSKEY)
        raise HttpError(401, exc.message) from exc
    return await _complete_challenge(request, user, payload)


# --- Refresh and logout ------------------------------------------------------


class _DeviceMismatch(Exception):
    def __init__(self, device: DeviceSession):
        self.device = device


def revoke_device_family(device: DeviceSession) -> int:
    """Revoke a device and every refresh token it holds (sync, in a transaction)."""

    if device.revoked_at is None:
        device.revoked_at = timezone.now()
        device.save(update_fields=["revoked_at", "updated_at"])
    # Pushes stop at once: delivery skips devices whose session is revoked.
    return UserSessionToken.objects.filter(
        device_session=device, is_revoked=False
    ).update(is_revoked=True)


@atomic_core
def _rotate_refresh(
    request, token_hash: str, device_id: str | None = None
) -> tuple[User, _IssuedSession] | _DeviceMismatch:
    """Revoke the presented refresh token and issue its replacement.

    The row lock makes a replayed token lose to the request that rotated it.
    A phone's token presented without that phone's install id revokes the
    whole device (theft signal, MOB-SEC-03); the revocation commits and the
    caller turns the returned mismatch into a 401.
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
            raise HttpError(401, "Sign in again on this device.")

    session.is_revoked = True
    session.save(update_fields=["is_revoked"])
    if device is None:
        # Issued before device sessions existed: adopt it into a new device row.
        device, _ = resolve_device(
            request, user=user, organisation_id=membership.organisation_id
        )
    else:
        ip, ua = _client_meta(request)
        device.last_seen_at = timezone.now()
        device.ip_address = ip
        device.organisation_id = membership.organisation_id
        meta = device_meta(request)
        if meta.client.is_mobile and meta.client.version:
            device.app_version = meta.client.version
        device.save(
            update_fields=[
                "last_seen_at",
                "ip_address",
                "organisation",
                "app_version",
                "updated_at",
            ]
        )
    issued = _new_session(
        request=request,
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
    result = await _rotate_refresh(request, hash_token(refresh_token), device_id)
    if isinstance(result, _DeviceMismatch):
        device = result.device
        logger.warning(
            "auth.refresh.device_mismatch user_id=%s device_session_id=%s",
            device.user_id,
            device.id,
        )
        if device.organisation_id:
            await _audit(
                organisation_id=device.organisation_id,
                actor_id=str(device.user_id),
                action=SecurityAuditEvent.Action.SESSION_REVOKED,
                request=request,
                resource_type="DeviceSession",
                resource_id=str(device.id),
                payload={"reason": "device_mismatch"},
            )
        raise HttpError(401, "Invalid or expired refresh token.")
    user, issued = result
    _log_access(
        event="auth.session.issued",
        request=request,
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
        await _audit(
            organisation_id=org_id,
            actor_id=str(user_id),
            action=SecurityAuditEvent.Action.SESSION_REVOKED,
            request=request,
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
            client_request_meta(self.request),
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
            client_request_meta(self.request),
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

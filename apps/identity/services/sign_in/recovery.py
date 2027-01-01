"""Password reset and email verification."""

import logging

from django.conf import settings
from django.utils import timezone

from apps.audit.models import SecurityAuditEvent
from apps.audit.services.security import record_security_event
from apps.common.db import atomic_core
from apps.common.exceptions import RateLimitedError, ValidationError
from apps.common.request_meta import request_meta
from apps.identity.models import OneTimeCode, User
from apps.identity.repositories import (
    membership_repository,
    session_token_repository,
    user_repository,
)
from apps.identity.services.events import client_fields, emit_user_event
from apps.identity.services.factors import otp as otp_service
from apps.identity.services.sign_in import throttle
from apps.identity.services.sign_in.registration import (
    hash_password,
    require_strong_password,
)

logger = logging.getLogger(__name__)


def _ip(request) -> str | None:
    return request_meta(request).ip or None


async def _organisation_id(user: User):
    membership = await membership_repository.afirst_active_for_user(user)
    return membership.organisation_id if membership else None


async def request_password_reset(request, *, email: str) -> None:
    """Send a reset code and link. Silent for unknown emails."""

    ip = _ip(request)
    window = int(getattr(settings, "OTP_REQUEST_WINDOW_SECONDS", 900))

    if ip:
        await throttle.hit(f"password-forgot-ip:{ip}", limit=20, window=window)

    user = await user_repository.aby_email((email or "").strip().lower())
    if user is None or not user.is_active:
        return

    ttl = int(getattr(settings, "PASSWORD_RESET_TTL_SECONDS", 1800))

    try:
        issued = await otp_service.issue_otp(
            user,
            OneTimeCode.Purpose.RESET_PASSWORD,
            OneTimeCode.Channel.EMAIL,
            ip=ip,
            destination=user.email,
            with_link_token=True,
            ttl_seconds=ttl,
        )
    except RateLimitedError:
        # Answer the same way as for unknown emails.
        logger.info("password reset throttled user_id=%s", user.id)
        return

    from apps.notifications.messaging.listeners.registry import apublish_direct

    await apublish_direct(
        "auth.password_reset_requested",
        {
            "user_id": str(user.id),
            "code": issued.code,
            "token": issued.token,
            "expires_minutes": ttl // 60,
            **client_fields(request_meta(request)),
        },
    )


@atomic_core
def _apply_password_reset(user: User, password_hash: str) -> None:
    user.password = password_hash
    fields = ["password", "updated_at"]

    if user.email_verified_at is None:
        user.email_verified_at = timezone.now()
        fields.append("email_verified_at")

    user.save(update_fields=fields)

    OneTimeCode.objects.filter(
        user=user,
        purpose=OneTimeCode.Purpose.RESET_PASSWORD,
        status=OneTimeCode.Status.PENDING,
    ).update(status=OneTimeCode.Status.SUPERSEDED)

    session_token_repository.revoke_for_user_id(user.id)


async def reset_password(
    request,
    *,
    new_password: str,
    token: str | None = None,
    email: str | None = None,
    code: str | None = None,
) -> User:
    require_strong_password(new_password)
    ip = _ip(request)

    if token:
        record = await otp_service.verify_link_token(
            token, OneTimeCode.Purpose.RESET_PASSWORD, ip=ip
        )
        user = record.user
    elif email and code:
        user = await user_repository.aby_email(email.strip().lower())
        if user is None:
            raise ValidationError(otp_service.INVALID_CODE)

        await otp_service.verify_otp(
            user, OneTimeCode.Purpose.RESET_PASSWORD, code, ip=ip
        )
    else:
        raise ValidationError("Enter the code from your email or use the link.")

    if not user.is_active:
        raise ValidationError(otp_service.INVALID_CODE)

    await _apply_password_reset(user, await hash_password(new_password))
    organisation_id = await _organisation_id(user)
    if organisation_id:
        await record_security_event(
            organisation_id=organisation_id,
            actor_id=str(user.id),
            action=SecurityAuditEvent.Action.PASSWORD_RESET,
            meta=request_meta(request),
        )

    await emit_user_event(
        user,
        "auth.password_changed",
        {"reason": "reset"},
        organisation_id=organisation_id,
        meta=request_meta(request),
    )

    return user


async def send_email_verification(request, user: User) -> bool:
    if user.email_verified_at is not None:
        return False

    meta = request_meta(request)
    await otp_service.send_otp(
        user,
        OneTimeCode.Purpose.VERIFY_EMAIL,
        OneTimeCode.Channel.EMAIL,
        ip=meta.ip or None,
        user_agent=meta.user_agent,
        destination=user.email,
        method="email",
    )

    return True


async def verify_email(request, *, email: str, code: str) -> User:
    ip = _ip(request)
    if ip:
        await throttle.hit(
            f"email-verify-ip:{ip}",
            limit=30,
            window=int(getattr(settings, "OTP_REQUEST_WINDOW_SECONDS", 900)),
        )

    user = await user_repository.aby_email((email or "").strip().lower())
    if user is None:
        raise ValidationError(otp_service.INVALID_CODE)
    if user.email_verified_at is not None:
        return user

    await otp_service.verify_otp(user, OneTimeCode.Purpose.VERIFY_EMAIL, code, ip=ip)
    user.email_verified_at = timezone.now()
    await user.asave(update_fields=["email_verified_at", "updated_at"])
    organisation_id = await _organisation_id(user)
    if organisation_id:
        await record_security_event(
            organisation_id=organisation_id,
            actor_id=str(user.id),
            action=SecurityAuditEvent.Action.EMAIL_VERIFIED,
            meta=request_meta(request),
        )

    return user

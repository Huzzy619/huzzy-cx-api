"""One-time codes sent by email or SMS.

Codes are stored as HMAC-SHA256 digests, expire after ``OTP_TTL_SECONDS``,
lock after ``OTP_MAX_ATTEMPTS`` wrong guesses and can be used once. Issuing a
new code for the same purpose supersedes the previous one. Requests and
verifies are throttled per user and per IP.
"""

import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from apps.common.db import atomic_core
from apps.common.exceptions import ValidationError
from apps.identity.models import OneTimeCode, User
from apps.identity.services.sign_in import throttle

INVALID_CODE = "That code is invalid or has expired."


@dataclass
class IssuedCode:
    record: OneTimeCode
    code: str
    token: str = ""


def _setting(name: str, default: int) -> int:
    return int(getattr(settings, name, default) or default)


def _digest(user_id, purpose: str, value: str) -> str:
    key = settings.SECRET_KEY.encode()
    message = f"{user_id}:{purpose}:{value}".encode()
    return hmac.new(key, message, hashlib.sha256).hexdigest()


def _token_digest(token: str) -> str:
    key = settings.SECRET_KEY.encode()
    return hmac.new(key, f"link:{token}".encode(), hashlib.sha256).hexdigest()


def generate_code() -> str:
    return f"{secrets.randbelow(1_000_000):06d}"


async def _throttle_issue(
    user: User, purpose: str, channel: str, ip: str | None
) -> None:
    window = _setting("OTP_REQUEST_WINDOW_SECONDS", 900)
    limit = _setting("OTP_REQUEST_LIMIT", 5)
    await throttle.cooldown(
        f"otp-issue:{user.id}:{purpose}:{channel}",
        seconds=int(getattr(settings, "OTP_RESEND_COOLDOWN_SECONDS", 30)),
    )
    await throttle.hit(f"otp-issue:{user.id}:{purpose}", limit=limit, window=window)

    if ip:
        await throttle.hit(f"otp-issue-ip:{ip}", limit=limit * 4, window=window)


@atomic_core
def _store_code(
    *,
    user: User,
    purpose: str,
    channel: str,
    code_hash: str,
    token_hash: str,
    destination: str,
    ttl: int,
    ip: str | None,
) -> OneTimeCode:
    now = timezone.now()
    OneTimeCode.objects.filter(
        user=user, purpose=purpose, status=OneTimeCode.Status.PENDING
    ).update(status=OneTimeCode.Status.SUPERSEDED, updated_at=now)

    return OneTimeCode.objects.create(
        user=user,
        purpose=purpose,
        channel=channel,
        code_hash=code_hash,
        token_hash=token_hash,
        destination=destination[:255],
        expires_at=now + timedelta(seconds=ttl),
        ip_address=ip,
    )


async def issue_otp(
    user: User,
    purpose: str,
    channel: str,
    *,
    ip: str | None = None,
    destination: str = "",
    with_link_token: bool = False,
    ttl_seconds: int | None = None,
) -> IssuedCode:
    await _throttle_issue(user, purpose, channel, ip)
    code = generate_code()
    token = secrets.token_urlsafe(32) if with_link_token else ""
    record = await _store_code(
        user=user,
        purpose=purpose,
        channel=channel,
        code_hash=_digest(user.id, purpose, code),
        token_hash=_token_digest(token) if token else "",
        destination=destination,
        ttl=ttl_seconds or _setting("OTP_TTL_SECONDS", 600),
        ip=ip,
    )

    return IssuedCode(record=record, code=code, token=token)


async def send_otp(
    user: User,
    purpose: str,
    channel: str,
    *,
    ip: str | None = None,
    user_agent: str = "",
    destination: str = "",
    method: str = "",
) -> IssuedCode:
    """Issue a code and deliver it. The code only travels in the task message."""

    from apps.notifications.messaging.listeners.registry import apublish_direct

    issued = await issue_otp(user, purpose, channel, ip=ip, destination=destination)
    await apublish_direct(
        "auth.otp_requested",
        {
            "user_id": str(user.id),
            "purpose": purpose,
            "channel": channel,
            "method": method or channel,
            "destination": destination,
            "code": issued.code,
            "expires_minutes": _setting("OTP_TTL_SECONDS", 600) // 60,
            "ip_address": ip or "",
            "user_agent": user_agent,
        },
    )

    return issued


async def _check_attempt_budget(user: User, ip: str | None) -> None:
    window = _setting("OTP_REQUEST_WINDOW_SECONDS", 900)
    limit = _setting("OTP_MAX_ATTEMPTS", 5) * 4
    await throttle.hit(f"otp-verify:{user.id}", limit=limit, window=window)

    if ip:
        await throttle.hit(f"otp-verify-ip:{ip}", limit=limit * 3, window=window)


@atomic_core
def _consume_code(
    *,
    user: User,
    purpose: str,
    code: str,
    channel: str | None,
    max_attempts: int,
) -> tuple[OneTimeCode | None, ValidationError | None]:
    """Consume or count a guess. Errors are returned, not raised, so the
    attempt count and lockout commit with the failure."""

    query = OneTimeCode.objects.select_for_update().filter(
        user=user, purpose=purpose, status=OneTimeCode.Status.PENDING
    )

    if channel:
        query = query.filter(channel=channel)

    record = query.order_by("-created_at").first()
    now = timezone.now()

    if record is None:
        return None, ValidationError(INVALID_CODE)

    if record.expires_at <= now:
        record.status = OneTimeCode.Status.EXPIRED
        record.save(update_fields=["status", "updated_at"])
        return record, ValidationError(INVALID_CODE)

    if not hmac.compare_digest(record.code_hash, _digest(user.id, purpose, code)):
        record.attempts += 1
        if record.attempts >= max_attempts:
            record.status = OneTimeCode.Status.LOCKED

        record.save(update_fields=["attempts", "status", "updated_at"])
        return record, ValidationError(
            INVALID_CODE,
            attempts_remaining=max(max_attempts - record.attempts, 0),
        )

    record.status = OneTimeCode.Status.CONSUMED
    record.consumed_at = now
    record.save(update_fields=["status", "consumed_at", "updated_at"])

    return record, None


async def verify_otp(
    user: User,
    purpose: str,
    code: str,
    *,
    ip: str | None = None,
    channel: str | None = None,
) -> OneTimeCode:
    """Consume the pending code for ``purpose``. Raises ``ValidationError``."""

    await _check_attempt_budget(user, ip)

    record, error = await _consume_code(
        user=user,
        purpose=purpose,
        code=(code or "").strip().replace(" ", ""),
        channel=channel,
        max_attempts=_setting("OTP_MAX_ATTEMPTS", 5),
    )
    if error is not None:
        raise error
    if record is None:
        raise ValidationError("Invalid or expired code.")

    return record


@atomic_core
def _consume_link_token(token_hash: str, purpose: str) -> OneTimeCode:
    record = (
        OneTimeCode.objects.select_for_update()
        .select_related("user")
        .filter(
            token_hash=token_hash,
            purpose=purpose,
            status=OneTimeCode.Status.PENDING,
        )
        .first()
    )
    if record is None or record.expires_at <= timezone.now():
        raise ValidationError(INVALID_CODE)

    record.status = OneTimeCode.Status.CONSUMED
    record.consumed_at = timezone.now()
    record.save(update_fields=["status", "consumed_at", "updated_at"])

    return record


async def verify_link_token(
    token: str, purpose: str, *, ip: str | None = None
) -> OneTimeCode:
    """Consume a pending code by its link token (password reset links)."""

    if ip:
        await throttle.hit(
            f"otp-link-ip:{ip}",
            limit=_setting("OTP_MAX_ATTEMPTS", 5) * 6,
            window=_setting("OTP_REQUEST_WINDOW_SECONDS", 900),
        )

    if not token:
        raise ValidationError(INVALID_CODE)

    return await _consume_link_token(_token_digest(token), purpose)


def mask_email(email: str) -> str:
    local, _, domain = (email or "").partition("@")
    if not domain:
        return email

    visible = local[:2] if len(local) > 2 else local[:1]
    return f"{visible}{'•' * max(len(local) - len(visible), 1)}@{domain}"


def mask_phone(phone: str) -> str:
    digits = phone or ""
    if len(digits) <= 4:
        return digits

    return f"{digits[:4]}{'•' * (len(digits) - 6)}{digits[-2:]}"

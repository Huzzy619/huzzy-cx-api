"""Limits on guessing passwords and on finding out who has an account.

A guess counts against three limits: this account from this address, this
account from anywhere, and this address on any account. The first is the lowest,
so a stranger elsewhere cannot easily lock someone out of their own account.
"""

import hashlib

from asgiref.sync import sync_to_async
from django.conf import settings
from django.contrib.auth.hashers import make_password

from apps.common.request_meta import RequestMeta
from apps.identity.models import User
from apps.identity.services.sign_in import throttle


async def password_matches(
    meta: RequestMeta, *, email: str, user: User | None, password: str
) -> bool:
    """Check a password within the limits. Raises once there are too many tries."""

    await count_guess(meta.ip, email)

    if user is None:
        # Spend the same time as for a real account, so timing gives nothing away.
        await sync_to_async(make_password, thread_sensitive=False)(password)
        return False

    if not await user.acheck_password(password):
        return False

    await forget_guess(meta.ip, email)
    return True


async def count_guess(ip: str | None, email: str) -> None:
    window = settings.AUTH_LOGIN_ATTEMPT_WINDOW_SECONDS
    for key, limit in _guess_limits(ip, email):
        await throttle.hit(key, limit=limit, window=window)


async def forget_guess(ip: str | None, email: str) -> None:
    """The password was right: only wrong ones use up the limits."""

    pair, *shared = [key for key, _ in _guess_limits(ip, email)]
    await throttle.reset(pair)

    for key in shared:
        await throttle.undo(key)


async def count_signup(ip: str | None) -> None:
    """Sign-up answers whether an email is taken, so it must not be automated."""

    await throttle.hit(
        f"signup-ip:{ip or 'unknown'}",
        limit=settings.AUTH_SIGNUP_ATTEMPT_LIMIT,
        window=settings.AUTH_LOGIN_ATTEMPT_WINDOW_SECONDS,
    )


def _guess_limits(ip: str | None, email: str) -> list[tuple[str, int]]:
    address = ip or "unknown"
    account = hashlib.sha256(email.strip().lower().encode()).hexdigest()
    return [
        (f"login:{account}:{address}", settings.AUTH_LOGIN_ATTEMPT_LIMIT),
        (f"login-account:{account}", settings.AUTH_LOGIN_ACCOUNT_LIMIT),
        (f"login-ip:{address}", settings.AUTH_LOGIN_IP_LIMIT),
    ]

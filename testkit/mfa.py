"""Helpers for enrolling MFA factors in tests.

Async tests use the ``a``-prefixed helpers; sync tests keep the plain ones.
"""

from __future__ import annotations

from datetime import timedelta

import pyotp
from asgiref.sync import async_to_sync
from django.utils import timezone

from apps.identity.crypto import encrypt_secret
from apps.identity.models import MfaFactor, User


async def aenroll_totp(user: User, *, is_default: bool = True) -> str:
    """Give ``user`` a confirmed authenticator factor and return its secret."""

    secret = pyotp.random_base32()
    await MfaFactor.objects.acreate(
        user=user,
        kind=MfaFactor.Kind.TOTP,
        is_default=is_default,
        confirmed_at=timezone.now(),
        secret_encrypted=encrypt_secret(secret),
    )
    user.mfa_enabled = True
    await user.asave(update_fields=["mfa_enabled"])
    return secret


async def aenroll_code_factor(
    user: User, kind: str, *, destination: str = ""
) -> MfaFactor:
    factor = await MfaFactor.objects.acreate(
        user=user,
        kind=kind,
        confirmed_at=timezone.now(),
        destination=destination,
    )
    user.mfa_enabled = True
    await user.asave(update_fields=["mfa_enabled"])
    return factor


def enroll_totp(user: User, *, is_default: bool = True) -> str:
    return async_to_sync(aenroll_totp)(user, is_default=is_default)


def enroll_code_factor(user: User, kind: str, *, destination: str = "") -> MfaFactor:
    return async_to_sync(aenroll_code_factor)(user, kind, destination=destination)


def totp_code(secret: str, *, step_offset: int = 0) -> str:
    """A code for the current time step plus ``step_offset`` (±1 is accepted)."""

    when = timezone.now() + timedelta(seconds=30 * step_offset)
    return pyotp.TOTP(secret).at(when)

"""Encrypt MFA secrets at rest with a Fernet key derived from ``SECRET_KEY``."""

from __future__ import annotations

import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings


def _fernet(secret_key: str | None = None) -> Fernet:
    raw = (secret_key or settings.SECRET_KEY).encode()
    digest = hashlib.sha256(b"kora-mfa-secret:" + raw).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt_secret(value: str, *, secret_key: str | None = None) -> str:
    return _fernet(secret_key).encrypt(value.encode()).decode()


def decrypt_secret(token: str, *, secret_key: str | None = None) -> str:
    if not token:
        return ""
    try:
        return _fernet(secret_key).decrypt(token.encode()).decode()
    except InvalidToken:
        return ""

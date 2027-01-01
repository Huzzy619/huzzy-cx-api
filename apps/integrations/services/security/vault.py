"""Organisation credential vault.

Plaintext is encrypted before it is stored and is never returned by the API.
"""

import base64
import hashlib
import json
import uuid
from typing import Any

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings

from apps.common.exceptions import NotFoundError
from apps.integrations.models import VaultSecret


def _fernet() -> Fernet:
    configured = getattr(settings, "VAULT_FERNET_KEY", "") or ""
    if configured:
        key = configured.encode("utf-8")
    else:
        digest = hashlib.sha256(settings.SECRET_KEY.encode("utf-8")).digest()
        key = base64.urlsafe_b64encode(digest)

    return Fernet(key)


def store_secret(*, organisation, payload: dict[str, Any]) -> str:
    """Encrypt ``payload`` and return its vault reference."""

    ref = f"vault://tenants/{organisation.id}/sources/{uuid.uuid4()}"
    token = _fernet().encrypt(json.dumps(payload).encode("utf-8"))
    VaultSecret.objects.create(
        organisation=organisation,
        ref=ref,
        ciphertext=token.decode("utf-8"),
    )

    return ref


def delete_secret(*, organisation_id, ref: str) -> None:
    if not ref:
        return
    VaultSecret.objects.filter(organisation_id=organisation_id, ref=ref).delete()


def load_secret(*, organisation_id, ref: str) -> dict[str, Any]:
    row = VaultSecret.objects.filter(organisation_id=organisation_id, ref=ref).first()
    return _decrypt(row)


async def aload_secret(*, organisation_id, ref: str) -> dict[str, Any]:
    row = await VaultSecret.objects.filter(
        organisation_id=organisation_id, ref=ref
    ).afirst()
    return _decrypt(row)


def _decrypt(row: VaultSecret | None) -> dict[str, Any]:
    if row is None:
        raise NotFoundError("Vault secret not found.")

    try:
        raw = _fernet().decrypt(row.ciphertext.encode("utf-8"))
    except InvalidToken as exc:
        raise NotFoundError("Vault secret not found.") from exc

    loaded = json.loads(raw.decode("utf-8"))
    if not isinstance(loaded, dict):
        raise NotFoundError("Vault secret not found.")

    return loaded

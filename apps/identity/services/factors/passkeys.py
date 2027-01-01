"""Passkey registration and sign-in with py_webauthn."""

import json
import logging

from django.conf import settings
from django.utils import timezone
from webauthn import (
    base64url_to_bytes,
    generate_authentication_options,
    generate_registration_options,
    options_to_json,
    verify_authentication_response,
    verify_registration_response,
)
from webauthn.helpers import bytes_to_base64url
from webauthn.helpers.structs import (
    AuthenticatorSelectionCriteria,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

from apps.common.cache import cache
from apps.common.db import atomic_core
from apps.common.exceptions import ValidationError
from apps.common.request_meta import request_meta
from apps.identity.models import MfaFactor, User, WebAuthnCredential
from apps.identity.services.events import DirectEvent, publish_staged, stage_user_event
from apps.identity.services.factors import mfa

logger = logging.getLogger(__name__)

CHALLENGE_TTL_SECONDS = 300


def _rp_id() -> str:
    return str(getattr(settings, "WEBAUTHN_RP_ID", "localhost"))


def _origins() -> list[str]:
    return list(getattr(settings, "WEBAUTHN_ORIGINS", ["http://localhost:3000"]))


async def _descriptors(user: User) -> list[PublicKeyCredentialDescriptor]:
    return [
        PublicKeyCredentialDescriptor(id=base64url_to_bytes(item.credential_id))
        async for item in WebAuthnCredential.objects.filter(user=user)
    ]


async def _pop_challenge(key: str) -> bytes:
    value = await cache.aget(key)
    await cache.adelete(key)

    if not value:
        raise ValidationError("The passkey request expired. Try again.")

    return base64url_to_bytes(value)


async def registration_options(user: User) -> dict:
    options = generate_registration_options(
        rp_id=_rp_id(),
        rp_name=str(getattr(settings, "WEBAUTHN_RP_NAME", "Kora CX")),
        user_id=user.id.bytes,
        user_name=user.email,
        user_display_name=user.full_name or user.email,
        exclude_credentials=await _descriptors(user),
        authenticator_selection=AuthenticatorSelectionCriteria(
            resident_key=ResidentKeyRequirement.PREFERRED,
            user_verification=UserVerificationRequirement.PREFERRED,
        ),
    )

    await cache.aset(
        f"webauthn:reg:{user.id}",
        bytes_to_base64url(options.challenge),
        timeout=CHALLENGE_TTL_SECONDS,
    )
    return json.loads(options_to_json(options))


@atomic_core
def _store_passkey(
    user: User,
    *,
    credential_id: str,
    public_key: str,
    sign_count: int,
    transports: list[str],
    label: str,
    organisation_id=None,
    request=None,
) -> tuple[MfaFactor, DirectEvent | None]:
    stored = WebAuthnCredential.objects.create(
        user=user,
        credential_id=credential_id,
        public_key=public_key,
        sign_count=sign_count,
        transports=transports,
        name=label,
    )

    factor = MfaFactor.objects.create(
        user=user, kind=MfaFactor.Kind.PASSKEY, credential=stored
    )
    mfa.activate_factor(
        user,
        factor,
        organisation_id=organisation_id,
        request=request,
        notify=False,
    )

    event = stage_user_event(
        user,
        "auth.passkey_added",
        {"passkey_name": label},
        organisation_id=organisation_id,
        meta=request_meta(request),
    )

    return factor, event


async def register(
    user: User,
    credential: dict,
    *,
    name: str = "",
    ip: str | None = None,
    organisation_id=None,
    request=None,
) -> MfaFactor:
    """Check a new passkey and save it.

    The challenge is removed when it is read, so an answer cannot be used twice.
    """

    await mfa.throttle_attempt(user, ip, "passkey-register")
    challenge = await _pop_challenge(f"webauthn:reg:{user.id}")

    try:
        verified = verify_registration_response(
            credential=credential,
            expected_challenge=challenge,
            expected_rp_id=_rp_id(),
            expected_origin=_origins(),
        )
    except Exception as exc:  # noqa: BLE001
        logger.info("passkey registration rejected user_id=%s: %s", user.id, exc)
        raise ValidationError("We couldn't verify that passkey.") from exc

    credential_id = bytes_to_base64url(verified.credential_id)
    if await WebAuthnCredential.objects.filter(credential_id=credential_id).aexists():
        raise ValidationError("That passkey is already registered.")

    transports = (credential.get("response") or {}).get("transports") or []
    factor, event = await _store_passkey(
        user,
        credential_id=credential_id,
        public_key=bytes_to_base64url(verified.credential_public_key),
        sign_count=verified.sign_count,
        transports=[str(t) for t in transports],
        label=(name or "").strip()[:80] or "Passkey",
        organisation_id=organisation_id,
        request=request,
    )

    await publish_staged(event)

    return factor


async def rename(user: User, factor_id: str, name: str) -> MfaFactor:
    factor = await mfa.get_factor(user, factor_id)
    if factor.credential is None:
        raise ValidationError("Only passkeys can be renamed.")

    label = (name or "").strip()[:80]
    if not label:
        raise ValidationError("Name is required.")

    credential = factor.credential
    if credential is None:
        raise ValidationError("Only passkeys can be renamed.")

    credential.name = label

    from asgiref.sync import sync_to_async

    await sync_to_async(credential.save)(update_fields=["name", "updated_at"])

    return factor


async def authentication_options(user: User) -> dict:
    descriptors = await _descriptors(user)
    if not descriptors:
        raise ValidationError("No passkey is registered for this account.")

    options = generate_authentication_options(
        rp_id=_rp_id(),
        allow_credentials=descriptors,
        user_verification=UserVerificationRequirement.PREFERRED,
    )

    await cache.aset(
        f"webauthn:auth:{user.id}",
        bytes_to_base64url(options.challenge),
        timeout=CHALLENGE_TTL_SECONDS,
    )

    return json.loads(options_to_json(options))


async def authenticate(user: User, credential: dict) -> WebAuthnCredential:
    challenge = await _pop_challenge(f"webauthn:auth:{user.id}")
    credential_id = str(credential.get("rawId") or credential.get("id") or "")
    stored = await WebAuthnCredential.objects.filter(
        user=user, credential_id=credential_id
    ).afirst()
    if stored is None:
        raise ValidationError("That passkey isn't registered to this account.")

    try:
        verified = verify_authentication_response(
            credential=credential,
            expected_challenge=challenge,
            expected_rp_id=_rp_id(),
            expected_origin=_origins(),
            credential_public_key=base64url_to_bytes(stored.public_key),
            credential_current_sign_count=stored.sign_count,
        )
    except Exception as exc:  # noqa: BLE001
        logger.info("passkey assertion rejected user_id=%s: %s", user.id, exc)
        raise ValidationError("We couldn't verify that passkey.") from exc

    now = timezone.now()
    stored.sign_count = verified.new_sign_count
    stored.last_used_at = now
    await stored.asave(update_fields=["sign_count", "last_used_at", "updated_at"])
    await MfaFactor.objects.filter(credential=stored).aupdate(last_used_at=now)

    return stored

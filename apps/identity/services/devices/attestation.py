"""Is this the genuine Kora app on a genuine phone? (MOB-BE-61, MOB-SEC-45)

The phone asks for a one-time challenge, then sends Apple's App Attest
attestation (iPhone) or a Play Integrity token (Android) made with it. We
record the result on its device session. It is a signal only: nothing is
refused because of it, so a failed or unavailable check never stops anyone
working. Tenants may choose to act on it later.
"""

import asyncio
import base64
import hashlib
import logging
import secrets
from dataclasses import dataclass
from pathlib import Path

import cbor2
import httpx
from cryptography import x509
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from django.conf import settings
from django.utils import timezone
from webauthn.helpers import validate_certificate_chain
from webauthn.helpers.exceptions import InvalidCertificateChain

from apps.common.cache import cache
from apps.common.db import release_db_connection
from apps.common.exceptions import ValidationError
from apps.identity.models import DeviceSession

logger = logging.getLogger(__name__)

Integrity = DeviceSession.Integrity
CHALLENGE_TTL_SECONDS = 300

APPLE_ROOT_PEM = Path(__file__).parents[2] / "certs/apple_app_attestation_root.pem"
APPLE_NONCE_OID = x509.ObjectIdentifier("1.2.840.113635.100.8.2")
AAGUID_PRODUCTION = b"appattest" + b"\x00" * 7
AAGUID_DEVELOPMENT = b"appattestdevelop"

PLAY_SCOPE = "https://www.googleapis.com/auth/playintegrity"
PLAY_DECODE_URL = (
    "https://playintegrity.googleapis.com/v1/{package}:decodeIntegrityToken"
)


@dataclass(frozen=True)
class Verdict:
    status: str
    # Short machine word for why, e.g. "nonce" or "device". Never a token.
    reason: str = ""


# --- Challenge ---------------------------------------------------------------


def _challenge_key(device_session_id: str) -> str:
    return f"attestation:challenge:{device_session_id}"


async def issue_challenge(device_session_id: str) -> str:
    challenge = secrets.token_urlsafe(32)
    await cache.aset(
        _challenge_key(device_session_id), challenge, timeout=CHALLENGE_TTL_SECONDS
    )
    return challenge


async def _take_challenge(device_session_id: str) -> str | None:
    """The challenge works once."""

    key = _challenge_key(device_session_id)
    challenge = await cache.aget(key)
    await cache.adelete(key)

    return challenge


# --- Recording the result ----------------------------------------------------


async def record(
    *,
    device_session_id: str,
    platform: str | None,
    bundle_id: str,
    token: str,
    key_id: str = "",
) -> str:
    """Check what the phone sent and store the result. Returns the status."""

    challenge = await _take_challenge(device_session_id)
    if challenge is None:
        raise ValidationError("Ask for a new challenge first.")

    if platform == "ios":
        provider = "app_attest"
    elif platform == "android":
        provider = "play_integrity"
    else:
        raise ValidationError("Device checks are for the Kora phone app.")

    if not token:
        # The phone can't attest (simulator, unsupported device, no Play services).
        verdict = Verdict(Integrity.UNAVAILABLE, "device")
    elif provider == "app_attest":
        verdict = await asyncio.to_thread(
            verify_app_attest,
            attestation=token,
            key_id=key_id,
            challenge=challenge,
            bundle_id=bundle_id,
        )
    else:
        verdict = await verify_play_integrity(
            token=token, challenge=challenge, package=bundle_id
        )

    await DeviceSession.objects.filter(id=device_session_id).aupdate(
        integrity=verdict.status,
        integrity_detail={"provider": provider, "reason": verdict.reason},
        integrity_checked_at=timezone.now(),
    )

    logger.info(
        "Device integrity checked",
        extra={
            "device_session_id": device_session_id,
            "provider": provider,
            "status": verdict.status,
            "reason": verdict.reason,
        },
    )

    return verdict.status


# --- App Attest (iPhone) -----------------------------------------------------


def _app_attest_app_id(bundle_id: str) -> str | None:
    """The configured "<team id>.<bundle id>" for this bundle, if any."""

    for app_id in settings.APP_ATTEST_APP_IDS:
        if bundle_id and app_id.endswith("." + bundle_id):
            return app_id
    return None


def _sha256(data: bytes) -> bytes:
    return hashlib.sha256(data).digest()


def verify_app_attest(
    *,
    attestation: str,
    key_id: str,
    challenge: str,
    bundle_id: str,
    root_pem: bytes | None = None,
) -> Verdict:
    """Apple's server-side steps for an attestation object, in order.

    https://developer.apple.com/documentation/devicecheck/validating-apps-that-connect-to-your-server
    """

    app_id = _app_attest_app_id(bundle_id)
    if app_id is None:
        return Verdict(Integrity.UNAVAILABLE, "not_configured")

    try:
        statement = cbor2.loads(base64.b64decode(attestation))
        x5c = statement["attStmt"]["x5c"]
        auth_data = statement["authData"]
        key_id_bytes = base64.b64decode(key_id)
        cred_cert = x509.load_der_x509_certificate(x5c[0])
    except Exception:  # noqa: BLE001 - anything unreadable is simply a failed check
        return Verdict(Integrity.FAILED, "malformed")

    if statement.get("fmt") != "apple-appattest":
        return Verdict(Integrity.FAILED, "format")

    # 1. The certificates chain to Apple's App Attestation root.
    try:
        validate_certificate_chain(
            x5c=x5c, pem_root_certs_bytes=[root_pem or APPLE_ROOT_PEM.read_bytes()]
        )
    except InvalidCertificateChain:
        return Verdict(Integrity.FAILED, "certificate_chain")

    # 2-4. The certificate's nonce is SHA256(authData + SHA256(challenge)).
    nonce = _sha256(auth_data + _sha256(challenge.encode()))

    try:
        extension = cred_cert.extensions.get_extension_for_oid(APPLE_NONCE_OID).value
    except x509.ExtensionNotFound:
        return Verdict(Integrity.FAILED, "nonce")

    # DER: SEQUENCE { [1] { OCTET STRING (32 bytes) } }, so the nonce ends it.
    if not isinstance(
        extension, x509.UnrecognizedExtension
    ) or not extension.value.endswith(b"\x04\x20" + nonce):
        return Verdict(Integrity.FAILED, "nonce")

    # 5. The key id is the SHA256 of the certificate's public key.
    public_key = cred_cert.public_key().public_bytes(
        Encoding.X962, PublicFormat.UncompressedPoint
    )
    if _sha256(public_key) != key_id_bytes:
        return Verdict(Integrity.FAILED, "key_id")

    # 6-9. authData names our app, is fresh, and is for this key.
    rp_id_hash, sign_count, aaguid, credential_id = _read_auth_data(auth_data)
    if rp_id_hash != _sha256(app_id.encode()):
        return Verdict(Integrity.FAILED, "app_id")
    if sign_count != 0:
        return Verdict(Integrity.FAILED, "counter")
    if credential_id != key_id_bytes:
        return Verdict(Integrity.FAILED, "key_id")
    if aaguid == AAGUID_PRODUCTION:
        return Verdict(Integrity.VERIFIED)
    if aaguid == AAGUID_DEVELOPMENT and settings.APP_ATTEST_ALLOW_DEVELOPMENT:
        return Verdict(Integrity.VERIFIED, "development")

    return Verdict(Integrity.FAILED, "environment")


def _read_auth_data(auth_data: bytes) -> tuple[bytes, int, bytes, bytes]:
    """rpIdHash (32) | flags (1) | signCount (4) | aaguid (16) | idLength (2) | id"""

    rp_id_hash = auth_data[0:32]
    sign_count = int.from_bytes(auth_data[33:37], "big")
    aaguid = auth_data[37:53]
    length = int.from_bytes(auth_data[53:55], "big")
    credential_id = auth_data[55 : 55 + length]

    return rp_id_hash, sign_count, aaguid, credential_id


# --- Play Integrity (Android) ------------------------------------------------


async def verify_play_integrity(*, token: str, challenge: str, package: str) -> Verdict:
    if package not in settings.PLAY_INTEGRITY_PACKAGES or not (
        settings.PLAY_INTEGRITY_SERVICE_ACCOUNT
    ):
        return Verdict(Integrity.UNAVAILABLE, "not_configured")

    try:
        payload = await decode_play_token(package=package, token=token)
    except Exception:  # noqa: BLE001 - Google down is "unavailable", not "failed"
        logger.warning("Play Integrity decode failed", exc_info=True)
        return Verdict(Integrity.UNAVAILABLE, "provider_error")

    return play_verdict(payload, challenge=challenge, package=package)


def play_verdict(payload: dict, *, challenge: str, package: str) -> Verdict:
    """Read Google's decoded verdict (tokenPayloadExternal)."""

    request = payload.get("requestDetails") or {}
    app = payload.get("appIntegrity") or {}
    device = payload.get("deviceIntegrity") or {}

    if (
        request.get("requestHash") != challenge
        or request.get("requestPackageName") != package
    ):
        return Verdict(Integrity.FAILED, "request")

    if app.get("appRecognitionVerdict") != "PLAY_RECOGNIZED":
        return Verdict(Integrity.FAILED, "app")
    if "MEETS_DEVICE_INTEGRITY" not in (device.get("deviceRecognitionVerdict") or []):
        return Verdict(Integrity.FAILED, "device")

    return Verdict(Integrity.VERIFIED)


async def decode_play_token(*, package: str, token: str) -> dict:
    """Ask Google to decrypt and verify the token."""

    # Two network calls follow: hand the pooled database connection back first.
    await release_db_connection()
    access_token = await asyncio.to_thread(_google_access_token)

    async with httpx.AsyncClient(timeout=10) as client:
        response = await client.post(
            PLAY_DECODE_URL.format(package=package),
            json={"integrity_token": token},
            headers={"Authorization": f"Bearer {access_token}"},
        )

    response.raise_for_status()
    return response.json()["tokenPayloadExternal"]


def _google_access_token() -> str:
    from google.auth.transport.requests import Request
    from google.oauth2 import service_account

    credentials = service_account.Credentials.from_service_account_info(
        settings.PLAY_INTEGRITY_SERVICE_ACCOUNT, scopes=[PLAY_SCOPE]
    )
    credentials.refresh(Request())

    return credentials.token

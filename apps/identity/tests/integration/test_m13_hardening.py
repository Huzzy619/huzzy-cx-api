"""M13: rate limits on the phone app's endpoints (MOB-BE-60) and the device
integrity signal from App Attest / Play Integrity (MOB-BE-61).
"""

import base64
import hashlib
import logging
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch

import cbor2
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from cryptography.x509.oid import NameOID
from django.test import override_settings

from apps.identity.models import DeviceSession
from apps.identity.services.devices import attestation
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient

pytestmark = [pytest.mark.integration, pytest.mark.django_db(transaction=True)]

SECRET = "m13-hardening-secret-32-bytes-ok"
SETTINGS = dict(
    AUTH_JWT_SECRET=SECRET,
    AUTH_TOKEN_SECRET=SECRET,
    AUTH_JWT_ALGORITHM="HS256",
    PUSH_PROVIDER="console",
)
PASSWORD = "secret-pass"
BUNDLE = "cx.kora.app"
APP_ID = f"TEAM123456.{BUNDLE}"


def _phone(platform="ios", device_id="7d1e2f3a-4b5c-4d6e-8f70-81a2b3c4d5e6"):
    return {
        "X-Kora-Client": f"mobile/1.4.0 ({platform})",
        "X-Kora-Device-Id": device_id,
        "X-Kora-Device-Name": "Test phone",
    }


IPHONE = _phone("ios")
ANDROID = _phone("android", device_id="0f1e2d3c-4b5a-4968-8776-655443322110")


@pytest.fixture(autouse=True)
def _env():
    with override_settings(**SETTINGS):
        yield


async def _signed_in(headers=IPHONE):
    user = await factories.UserFactory.create(password=PASSWORD)
    organisation = await factories.OrganisationFactory.create()
    await factories.MembershipFactory.create(
        organisation=organisation, user=user, role="supervisor"
    )

    response = await AuthenticatedTestAsyncClient().post(
        "/api/v1/auth/login",
        json={"email": user.email, "password": PASSWORD},
        headers=headers,
    )

    assert response.status_code == 200, response.content

    return user, AuthenticatedTestAsyncClient(token=response.json()["access_token"])


# --- Rate limits (MOB-BE-60) -------------------------------------------------


async def test_step_up_is_limited_per_user_and_logs_once(caplog):
    _user, client = await _signed_in()

    with override_settings(MOBILE_RATE_LIMITS_ENABLED=True):
        for _ in range(10):
            response = await client.post(
                "/api/v1/auth/step-up", json={"method": "biometric"}, headers=IPHONE
            )
            assert response.status_code == 200, response.content

        with caplog.at_level(logging.WARNING, logger="apps.common.rate_limits"):
            for _ in range(2):
                response = await client.post(
                    "/api/v1/auth/step-up",
                    json={"method": "biometric"},
                    headers=IPHONE,
                )
                assert response.status_code == 429

    assert response.headers.get("Retry-After")
    alerts = [r for r in caplog.records if r.message == "Mobile rate limit exceeded"]
    assert len(alerts) == 1
    assert alerts[0].limit == "step_up"


async def test_public_mobile_config_is_limited_per_ip():
    limits = {**_current_limits(), "mobile_config": _limit(None, 3, 60)}
    with (
        override_settings(MOBILE_RATE_LIMITS_ENABLED=True),
        patch.dict("apps.common.rate_limits.LIMITS", limits),
    ):
        client = AuthenticatedTestAsyncClient()
        codes = [
            (
                await client.get(
                    "/api/v1/mobile/config", META={"REMOTE_ADDR": "10.9.8.7"}
                )
            ).status_code
            for _ in range(4)
        ]

        other_ip = await client.get(
            "/api/v1/mobile/config", META={"REMOTE_ADDR": "10.9.8.8"}
        )

    assert codes == [200, 200, 200, 429]
    assert other_ip.status_code == 200


async def test_push_registration_is_limited():
    _user, client = await _signed_in()
    limits = {**_current_limits(), "push_register": _limit(2, 100, 3600)}
    body = {"token": "fcm-token-123", "app_environment": "production"}

    with (
        override_settings(MOBILE_RATE_LIMITS_ENABLED=True),
        patch.dict("apps.common.rate_limits.LIMITS", limits),
    ):
        codes = [
            (
                await client.put(
                    "/api/v1/notifications/devices", json=body, headers=IPHONE
                )
            ).status_code
            for _ in range(3)
        ]

    assert codes == [200, 200, 429]


def _limit(per_user, per_ip, window):
    from apps.common.rate_limits import Limit

    return Limit(per_user=per_user, per_ip=per_ip, window=window)


def _current_limits():
    from apps.common.rate_limits import LIMITS

    return dict(LIMITS)


# --- Attestation endpoints (MOB-BE-61) ---------------------------------------


async def _challenge(client, headers=IPHONE) -> str:
    response = await client.post("/api/v1/auth/attestation/challenge", headers=headers)
    assert response.status_code == 200, response.content
    assert response.json()["expires_in"] == attestation.CHALLENGE_TTL_SECONDS

    return response.json()["challenge"]


async def _device(user) -> DeviceSession:
    return await DeviceSession.objects.filter(user=user, kind="mobile").aget()


async def test_iphone_attestation_is_recorded_on_its_device_session():
    user, client = await _signed_in()
    challenge = await _challenge(client)
    verdict = attestation.Verdict(DeviceSession.Integrity.VERIFIED)
    with patch.object(attestation, "verify_app_attest", return_value=verdict) as check:
        response = await client.post(
            "/api/v1/auth/attestation",
            json={"bundle_id": BUNDLE, "token": "YXR0ZXN0", "key_id": "a2V5"},
            headers=IPHONE,
        )

    assert response.status_code == 200, response.content
    assert response.json() == {"integrity": "verified"}
    assert check.call_args.kwargs["challenge"] == challenge
    device = await _device(user)
    assert device.integrity == "verified"
    assert device.integrity_detail == {"provider": "app_attest", "reason": ""}
    assert device.integrity_checked_at is not None

    devices = await client.get("/api/v1/auth/devices", headers=IPHONE)
    assert devices.json()[0]["integrity"] == "verified"


async def test_a_challenge_works_once():
    _user, client = await _signed_in(ANDROID)
    await _challenge(client, ANDROID)
    verdict = attestation.Verdict(DeviceSession.Integrity.FAILED, "device")
    body = {"bundle_id": BUNDLE, "token": "play-token"}

    with patch.object(
        attestation, "verify_play_integrity", AsyncMock(return_value=verdict)
    ):
        first = await client.post(
            "/api/v1/auth/attestation", json=body, headers=ANDROID
        )
        again = await client.post(
            "/api/v1/auth/attestation", json=body, headers=ANDROID
        )

    # A failed check is still a 200: it is a signal, never a block.
    assert first.status_code == 200
    assert first.json() == {"integrity": "failed"}
    assert again.status_code == 400


async def test_a_phone_that_cannot_attest_reports_unavailable():
    user, client = await _signed_in()
    await _challenge(client)

    response = await client.post(
        "/api/v1/auth/attestation",
        json={"bundle_id": BUNDLE, "token": ""},
        headers=IPHONE,
    )

    assert response.json() == {"integrity": "unavailable"}
    assert (await _device(user)).integrity_detail["reason"] == "device"


async def test_device_checks_are_for_the_phone_app_only():
    user = await factories.UserFactory.create(password=PASSWORD)
    organisation = await factories.OrganisationFactory.create()
    await factories.MembershipFactory.create(organisation=organisation, user=user)
    login = await AuthenticatedTestAsyncClient().post(
        "/api/v1/auth/login", json={"email": user.email, "password": PASSWORD}
    )
    client = AuthenticatedTestAsyncClient(token=login.json()["access_token"])
    response = await client.post("/api/v1/auth/attestation/challenge")
    assert response.status_code == 400


# --- App Attest verification -------------------------------------------------


def _ca():
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Test Attestation Root")])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=30))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                key_cert_sign=True,
                crl_sign=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .sign(key, hashes.SHA256())
    )

    return key, cert


def _attestation(
    challenge: str,
    *,
    app_id=APP_ID,
    aaguid=attestation.AAGUID_PRODUCTION,
    counter=0,
    nonce_challenge=None,
):
    """A attestation object shaped like Apple's, signed by a test root."""

    root_key, root = _ca()
    leaf_key = ec.generate_private_key(ec.SECP256R1())
    public_key = leaf_key.public_key().public_bytes(
        Encoding.X962, PublicFormat.UncompressedPoint
    )
    key_id = hashlib.sha256(public_key).digest()
    auth_data = (
        hashlib.sha256(app_id.encode()).digest()
        + b"\x40"
        + counter.to_bytes(4, "big")
        + aaguid
        + len(key_id).to_bytes(2, "big")
        + key_id
    )

    client_data_hash = hashlib.sha256((nonce_challenge or challenge).encode()).digest()
    nonce = hashlib.sha256(auth_data + client_data_hash).digest()
    now = datetime.now(UTC)
    leaf = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "key")]))
        .issuer_name(root.subject)
        .public_key(leaf_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=30))
        .add_extension(
            x509.UnrecognizedExtension(
                attestation.APPLE_NONCE_OID,
                b"\x30\x24\xa1\x22\x04\x20" + nonce,
            ),
            critical=False,
        )
        .sign(root_key, hashes.SHA256())
    )

    statement = {
        "fmt": "apple-appattest",
        "attStmt": {"x5c": [leaf.public_bytes(Encoding.DER)], "receipt": b""},
        "authData": auth_data,
    }

    return (
        base64.b64encode(cbor2.dumps(statement)).decode(),
        base64.b64encode(key_id).decode(),
        root.public_bytes(Encoding.PEM),
    )


def _verify(challenge, token, key_id, root_pem, **kwargs):
    return attestation.verify_app_attest(
        attestation=token,
        key_id=key_id,
        challenge=challenge,
        bundle_id=BUNDLE,
        root_pem=root_pem,
        **kwargs,
    )


@override_settings(APP_ATTEST_APP_IDS=[APP_ID])
def test_app_attest_accepts_a_genuine_attestation():
    token, key_id, root = _attestation("challenge-1")
    assert _verify("challenge-1", token, key_id, root) == attestation.Verdict(
        "verified"
    )


@override_settings(APP_ATTEST_APP_IDS=[APP_ID])
def test_app_attest_rejects_wrong_challenge_app_counter_and_root():
    token, key_id, root = _attestation("challenge-1", nonce_challenge="other")
    assert _verify("challenge-1", token, key_id, root).reason == "nonce"

    token, key_id, root = _attestation("challenge-1", app_id="TEAM999999.cx.other")
    assert _verify("challenge-1", token, key_id, root).reason == "app_id"

    token, key_id, root = _attestation("challenge-1", counter=3)
    assert _verify("challenge-1", token, key_id, root).reason == "counter"

    token, key_id, _root = _attestation("challenge-1")
    _key, other_root = _ca()
    other_pem = other_root.public_bytes(Encoding.PEM)
    assert (
        _verify("challenge-1", token, key_id, other_pem).reason == "certificate_chain"
    )

    assert _verify("challenge-1", "bm90LWNib3I=", key_id, root).reason == "malformed"


@override_settings(APP_ATTEST_APP_IDS=[APP_ID])
def test_app_attest_development_builds_need_permission():
    token, key_id, root = _attestation("c", aaguid=attestation.AAGUID_DEVELOPMENT)
    assert _verify("c", token, key_id, root).reason == "environment"

    with override_settings(APP_ATTEST_ALLOW_DEVELOPMENT=True):
        assert _verify("c", token, key_id, root) == attestation.Verdict(
            "verified", "development"
        )


def test_app_attest_without_settings_is_unavailable():
    token, key_id, root = _attestation("c")
    with override_settings(APP_ATTEST_APP_IDS=[]):
        assert _verify("c", token, key_id, root).status == "unavailable"


def test_the_bundled_apple_root_is_the_app_attestation_root():
    cert = x509.load_pem_x509_certificate(attestation.APPLE_ROOT_PEM.read_bytes())
    assert "Apple App Attestation Root CA" in cert.subject.rfc4514_string()
    fingerprint = cert.fingerprint(hashes.SHA256()).hex()
    assert fingerprint.startswith("1cb9823ba28ba6ad")


# --- Play Integrity verification ---------------------------------------------


def _play(**overrides):
    payload = {
        "requestDetails": {"requestHash": "c", "requestPackageName": BUNDLE},
        "appIntegrity": {"appRecognitionVerdict": "PLAY_RECOGNIZED"},
        "deviceIntegrity": {"deviceRecognitionVerdict": ["MEETS_DEVICE_INTEGRITY"]},
    }

    payload.update(overrides)
    return payload


def test_play_verdicts():
    check = attestation.play_verdict
    assert check(_play(), challenge="c", package=BUNDLE).status == "verified"
    assert check(_play(), challenge="other", package=BUNDLE).reason == "request"
    sideloaded = _play(appIntegrity={"appRecognitionVerdict": "UNRECOGNIZED_VERSION"})
    assert check(sideloaded, challenge="c", package=BUNDLE).reason == "app"
    rooted = _play(deviceIntegrity={"deviceRecognitionVerdict": []})
    assert check(rooted, challenge="c", package=BUNDLE).reason == "device"


@override_settings(
    PLAY_INTEGRITY_PACKAGES=[BUNDLE], PLAY_INTEGRITY_SERVICE_ACCOUNT={"type": "x"}
)
async def test_play_integrity_outage_is_unavailable_not_failed():
    with patch.object(
        attestation, "decode_play_token", AsyncMock(side_effect=RuntimeError("down"))
    ):
        verdict = await attestation.verify_play_integrity(
            token="t", challenge="c", package=BUNDLE
        )

    assert verdict == attestation.Verdict("unavailable", "provider_error")

    with patch.object(
        attestation, "decode_play_token", AsyncMock(return_value=_play())
    ):
        verdict = await attestation.verify_play_integrity(
            token="t", challenge="c", package=BUNDLE
        )

    assert verdict.status == "verified"

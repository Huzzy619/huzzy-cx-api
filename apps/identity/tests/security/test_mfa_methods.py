"""Optional MFA: authenticator, email, SMS and passkey factors."""

from datetime import timedelta
from unittest import mock

import pyotp
import pytest
from django.core.cache import cache
from django.test import override_settings
from django.utils import timezone

from apps.identity.models import MfaFactor, OrganisationMembership, WebAuthnCredential
from apps.identity.services.factors import mfa
from apps.notifications.messaging.email.handlers.console_sender import (
    outbox as email_outbox,
)
from apps.notifications.messaging.sms.handlers.console import outbox as sms_outbox
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient
from testkit.mfa import aenroll_code_factor, aenroll_totp, totp_code
from testkit.tokens import aissue_hs256_token
from testkit.webauthn import SoftAuthenticator

pytestmark = pytest.mark.security

SECRET = "mfa-methods-test-secret"
SETTINGS = dict(
    AUTH_JWT_SECRET=SECRET,
    AUTH_TOKEN_SECRET=SECRET,
    AUTH_JWT_ALGORITHM="HS256",
    EMAIL_PROVIDER="console",
    SMS_PROVIDER="console",
    OTP_RESEND_COOLDOWN_SECONDS=0,
    WEBAUTHN_RP_ID="localhost",
    WEBAUTHN_ORIGINS=["http://localhost:3000"],
)
CODE = "246810"
PASSWORD = "secret-pass-123"


@pytest.fixture(autouse=True)
def _isolate():
    cache.clear()
    email_outbox.clear()
    sms_outbox.clear()

    with (
        override_settings(**SETTINGS),
        mock.patch(
            "apps.identity.services.factors.otp.generate_code", return_value=CODE
        ),
    ):
        yield

    cache.clear()


@pytest.fixture
def member(db):
    organisation = factories.OrganisationFactory()
    user = factories.UserFactory(password=PASSWORD)
    factories.MembershipFactory(
        organisation=organisation, user=user, role=OrganisationMembership.Role.ADMIN
    )

    return user, organisation


async def _client(user, organisation) -> AuthenticatedTestAsyncClient:
    token = await aissue_hs256_token(
        subject=str(user.pk), organisation_id=str(organisation.id), secret=SECRET
    )
    return AuthenticatedTestAsyncClient(token=token)


def _anonymous() -> AuthenticatedTestAsyncClient:
    return AuthenticatedTestAsyncClient()


async def _post(
    client: AuthenticatedTestAsyncClient, path: str, body: dict | None = None
):
    return await client.post(path, json=body or {})


async def _login(user) -> dict:
    response = await _post(
        _anonymous(), "/api/v1/auth/login", {"email": user.email, "password": PASSWORD}
    )
    assert response.status_code == 200
    return response.json()


# --- Authenticator app --------------------------------------------------------


async def test_totp_setup_uri_round_trips(member):
    user, organisation = member
    client = await _client(user, organisation)
    response = await _post(client, "/api/v1/auth/me/mfa/totp/setup")
    assert response.status_code == 200
    body = response.json()
    parsed = pyotp.parse_uri(body["otpauth_uri"])
    assert parsed.secret == body["secret"]
    assert parsed.issuer == body["issuer"] == "Kora CX"
    assert parsed.name == user.email
    assert body["otpauth_uri"].startswith("otpauth://totp/")
    assert body["secret_grouped"].replace(" ", "") == body["secret"]
    assert not (await MfaFactor.objects.aget(pk=body["factor_id"])).confirmed_at


async def test_totp_confirm_enables_mfa_and_rejects_replay(member):
    user, organisation = member
    client = await _client(user, organisation)
    setup = await _post(client, "/api/v1/auth/me/mfa/totp/setup")
    secret = setup.json()["secret"]

    wrong = await _post(client, "/api/v1/auth/me/mfa/totp/confirm", {"code": "000000"})
    assert wrong.status_code >= 400
    code = totp_code(secret)
    confirmed = await _post(client, "/api/v1/auth/me/mfa/totp/confirm", {"code": code})
    assert confirmed.status_code == 200
    assert confirmed.json()["is_default"] is True
    await user.arefresh_from_db()
    assert user.mfa_enabled is True

    factor = await MfaFactor.objects.aget(user=user, kind=MfaFactor.Kind.TOTP)
    assert await mfa.verify_totp_code(factor, code) is False
    assert secret not in factor.secret_encrypted


async def test_totp_rejects_codes_older_than_the_last_used_step(db):
    user = await factories.UserFactory.create()
    secret = await aenroll_totp(user)
    factor = await MfaFactor.objects.aget(user=user)
    assert await mfa.verify_totp_code(factor, totp_code(secret, step_offset=1))
    await factor.arefresh_from_db()
    assert await mfa.verify_totp_code(factor, totp_code(secret)) is False
    assert (
        await mfa.verify_totp_code(factor, totp_code(secret, step_offset=-1)) is False
    )


async def test_login_with_totp_and_legacy_field(member):
    user, _ = member
    secret = await aenroll_totp(user)
    challenge = await _login(user)
    assert challenge["mfa_required"] is True

    response = await _post(
        _anonymous(),
        "/api/v1/auth/mfa/challenge",
        {"temp_token": challenge["temp_token"], "totp_code": totp_code(secret)},
    )

    assert response.status_code == 200
    assert response.json()["access_token"]


# --- Email and SMS -----------------------------------------------------------


async def test_email_factor_enrol_and_login(member):
    user, organisation = member
    client = await _client(user, organisation)
    started = await _post(client, "/api/v1/auth/me/mfa/email/enable")
    assert started.status_code == 200
    assert started.json()["destination"] == mfa.otp_service.mask_email(user.email)
    assert CODE in email_outbox[-1].text

    confirmed = await _post(client, "/api/v1/auth/me/mfa/email/confirm", {"code": CODE})
    assert confirmed.status_code == 200
    assert confirmed.json()["kind"] == "email"

    challenge = await _login(user)
    assert challenge["methods"] == ["email"]
    assert challenge["masked_email"]

    sent = await _post(
        _anonymous(),
        "/api/v1/auth/mfa/send",
        {"temp_token": challenge["temp_token"], "method": "email"},
    )

    assert sent.status_code == 200
    assert email_outbox[-1].recipient_list == [user.email]

    wrong = await _post(
        _anonymous(),
        "/api/v1/auth/mfa/verify",
        {"temp_token": challenge["temp_token"], "method": "email", "code": "999999"},
    )

    assert wrong.status_code == 401

    ok = await _post(
        _anonymous(),
        "/api/v1/auth/mfa/verify",
        {"temp_token": challenge["temp_token"], "method": "email", "code": CODE},
    )

    assert ok.status_code == 200
    assert ok.json()["access_token"]


async def test_sms_factor_enrol_and_login(member):
    user, organisation = member
    client = await _client(user, organisation)
    started = await _post(
        client, "/api/v1/auth/me/mfa/sms/enable", {"phone_number": "+234 801 234 5678"}
    )
    assert started.status_code == 200
    assert sms_outbox[-1][0] == "+2348012345678"
    assert CODE in sms_outbox[-1][1]
    confirmed = await _post(client, "/api/v1/auth/me/mfa/sms/confirm", {"code": CODE})
    assert confirmed.status_code == 200
    await user.arefresh_from_db()
    assert user.phone_number == "+2348012345678"

    challenge = await _login(user)
    assert challenge["methods"] == ["sms"]
    assert challenge["masked_phone"].endswith("78")

    await _post(
        _anonymous(),
        "/api/v1/auth/mfa/send",
        {"temp_token": challenge["temp_token"], "method": "sms"},
    )

    assert sms_outbox[-1][0] == "+2348012345678"

    ok = await _post(
        _anonymous(),
        "/api/v1/auth/mfa/verify",
        {"temp_token": challenge["temp_token"], "method": "sms", "code": CODE},
    )

    assert ok.status_code == 200


async def test_cannot_send_code_for_method_not_set_up(member):
    user, _ = member
    await aenroll_totp(user)
    challenge = await _login(user)
    response = await _post(
        _anonymous(),
        "/api/v1/auth/mfa/send",
        {"temp_token": challenge["temp_token"], "method": "sms"},
    )

    assert response.status_code == 400


async def test_methods_listed_with_default_first_choice(member):
    user, _ = member
    await aenroll_totp(user, is_default=False)
    await aenroll_code_factor(user, MfaFactor.Kind.SMS, destination="+2348012345678")
    await MfaFactor.objects.filter(user=user, kind=MfaFactor.Kind.SMS).aupdate(
        is_default=True
    )
    challenge = await _login(user)
    assert set(challenge["methods"]) == {"totp", "sms"}
    assert challenge["default_method"] == "sms"


# --- Passkeys ------------------------------------------------------------------


async def test_passkey_registration_and_login(member):
    user, organisation = member
    client = await _client(user, organisation)
    authenticator = SoftAuthenticator()

    options = (
        await _post(client, "/api/v1/auth/me/mfa/passkeys/register/options")
    ).json()
    assert options["rp"]["id"] == "localhost"

    registered = await _post(
        client,
        "/api/v1/auth/me/mfa/passkeys/register/verify",
        {"credential": authenticator.register(options), "name": "MacBook"},
    )

    assert registered.status_code == 200, registered.content
    assert registered.json()["label"] == "MacBook"
    stored = await WebAuthnCredential.objects.aget(user=user)
    assert stored.credential_id == authenticator.credential_b64

    challenge = await _login(user)
    assert challenge["methods"] == ["passkey"]

    login_options = (
        await _post(
            _anonymous(),
            "/api/v1/auth/mfa/passkey/options",
            {"temp_token": challenge["temp_token"]},
        )
    ).json()

    assert login_options["allowCredentials"][0]["id"] == authenticator.credential_b64

    verified = await _post(
        _anonymous(),
        "/api/v1/auth/mfa/passkey/verify",
        {
            "temp_token": challenge["temp_token"],
            "credential": authenticator.assert_(login_options),
        },
    )

    assert verified.status_code == 200, verified.content
    assert verified.json()["access_token"]
    await stored.arefresh_from_db()
    assert stored.sign_count == 1


async def test_passkey_assertion_with_wrong_challenge_is_rejected(member):
    user, organisation = member
    client = await _client(user, organisation)
    authenticator = SoftAuthenticator()
    options = (
        await _post(client, "/api/v1/auth/me/mfa/passkeys/register/options")
    ).json()
    await _post(
        client,
        "/api/v1/auth/me/mfa/passkeys/register/verify",
        {"credential": authenticator.register(options)},
    )

    challenge = await _login(user)
    await _post(
        _anonymous(),
        "/api/v1/auth/mfa/passkey/options",
        {"temp_token": challenge["temp_token"]},
    )

    forged = authenticator.assert_({"challenge": "bm90LXRoZS1jaGFsbGVuZ2U"})
    response = await _post(
        _anonymous(),
        "/api/v1/auth/mfa/passkey/verify",
        {"temp_token": challenge["temp_token"], "credential": forged},
    )

    assert response.status_code == 401


async def test_passkey_from_wrong_origin_is_rejected(member):
    user, organisation = member
    client = await _client(user, organisation)
    options = (
        await _post(client, "/api/v1/auth/me/mfa/passkeys/register/options")
    ).json()
    phishing = SoftAuthenticator(origin="https://kora-login.example")
    response = await _post(
        client,
        "/api/v1/auth/me/mfa/passkeys/register/verify",
        {"credential": phishing.register(options)},
    )

    assert response.status_code >= 400
    assert not await WebAuthnCredential.objects.filter(user=user).aexists()


# --- Management ------------------------------------------------------------------


async def test_status_default_and_remove(member):
    user, organisation = member
    client = await _client(user, organisation)
    await aenroll_totp(user)
    sms = await aenroll_code_factor(
        user, MfaFactor.Kind.SMS, destination="+2348012345678"
    )

    status = (await client.get("/api/v1/auth/me/mfa")).json()
    assert status["enabled"] is True
    assert {factor["kind"] for factor in status["factors"]} == {"totp", "sms"}
    assert status["snooze_options"] == [1, 3, 7, 14]

    updated = await client.patch(
        f"/api/v1/auth/me/mfa/{sms.id}", json={"is_default": True}
    )
    assert updated.status_code == 200
    assert (await MfaFactor.objects.aget(user=user, is_default=True)).pk == sms.pk

    refused = await _post(
        client, f"/api/v1/auth/me/mfa/{sms.id}/remove", {"password": "nope"}
    )
    assert refused.status_code >= 400
    removed = await _post(
        client, f"/api/v1/auth/me/mfa/{sms.id}/remove", {"password": PASSWORD}
    )
    assert removed.status_code == 200
    assert not await MfaFactor.objects.filter(pk=sms.pk).aexists()


async def test_removing_last_factor_turns_mfa_off(member):
    user, organisation = member
    client = await _client(user, organisation)
    secret = await aenroll_totp(user)
    factor = await MfaFactor.objects.aget(user=user)
    response = await _post(
        client, f"/api/v1/auth/me/mfa/{factor.id}/remove", {"code": totp_code(secret)}
    )
    assert response.status_code == 200
    await user.arefresh_from_db()
    assert user.mfa_enabled is False
    assert (await _login(user))["mfa_required"] is False


async def test_other_users_factor_is_not_found(member):
    user, organisation = member
    stranger = await factories.UserFactory.create()
    await aenroll_totp(stranger)
    factor = await MfaFactor.objects.aget(user=stranger)
    response = await _post(
        await _client(user, organisation),
        f"/api/v1/auth/me/mfa/{factor.id}/remove",
        {"password": PASSWORD},
    )

    assert response.status_code == 404


# --- Setup prompt and snooze -----------------------------------------------------


async def test_setup_prompt_lifecycle(member):
    user, organisation = member
    now = timezone.now()
    assert await mfa.mfa_setup_prompt(user, now=now) is True
    assert (await _login(user))["mfa_setup_prompt"] is True

    client = await _client(user, organisation)
    snoozed = await _post(client, "/api/v1/auth/me/mfa/snooze", {"days": 3})
    assert snoozed.status_code == 200
    assert snoozed.json()["skip_count"] == 1
    await user.arefresh_from_db()
    assert await mfa.mfa_setup_prompt(user) is False
    assert (await _login(user))["mfa_setup_prompt"] is False
    later = now + timedelta(days=3, minutes=1)
    assert await mfa.mfa_setup_prompt(user, now=later) is True

    await aenroll_totp(user)
    assert await mfa.mfa_setup_prompt(user, now=now + timedelta(days=30)) is False


async def test_confirming_a_factor_clears_the_snooze(member):
    user, organisation = member
    client = await _client(user, organisation)
    await _post(client, "/api/v1/auth/me/mfa/snooze", {"days": 7})
    setup = await _post(client, "/api/v1/auth/me/mfa/totp/setup")
    await _post(
        client,
        "/api/v1/auth/me/mfa/totp/confirm",
        {"code": totp_code(setup.json()["secret"])},
    )

    await user.arefresh_from_db()
    assert user.mfa_prompt_snoozed_until is None
    assert user.mfa_prompt_skip_count == 0


@pytest.mark.parametrize("days", [0, 2, 5, 30, -1])
async def test_snooze_rejects_values_outside_the_list(member, days):
    user, organisation = member
    response = await _post(
        await _client(user, organisation), "/api/v1/auth/me/mfa/snooze", {"days": days}
    )
    assert response.status_code >= 400
    await user.arefresh_from_db()
    assert user.mfa_prompt_snoozed_until is None


async def test_me_reports_mfa_flags(member):
    user, organisation = member
    body = (await (await _client(user, organisation)).get("/api/v1/auth/me")).json()
    assert body["mfa_enabled"] is False
    assert body["mfa_setup_prompt"] is True


async def test_confirm_factor_rolls_back_when_activation_fails(member):
    user, _ = member
    await aenroll_totp(user)
    pending = await MfaFactor.objects.acreate(user=user, kind=MfaFactor.Kind.TOTP)

    with (
        mock.patch.object(mfa, "activate_factor", side_effect=RuntimeError("boom")),
        pytest.raises(RuntimeError),
    ):
        await mfa._confirm_factor(user, pending)

    # The old confirmed factor survives because the delete rolled back.
    assert await MfaFactor.objects.filter(
        user=user, kind=MfaFactor.Kind.TOTP, confirmed_at__isnull=False
    ).aexists()

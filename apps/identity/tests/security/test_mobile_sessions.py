"""Mobile sessions and devices (research/mobile M02: MOB-BE-03, -10, -11, -12)."""

from datetime import timedelta

import pytest
from django.test import RequestFactory, override_settings
from django.utils import timezone

from apps.audit.models import SecurityAuditEvent
from apps.common.client import ClientMiddleware, parse_client_header, upgrade_required
from apps.identity.models import DeviceSession, OrganisationMembership, UserSessionToken
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient
from testkit.mfa import aenroll_totp, totp_code

pytestmark = pytest.mark.security

SECRET = "mobile-sessions-test-secret"
AUTH_SETTINGS = dict(
    AUTH_JWT_SECRET=SECRET,
    AUTH_TOKEN_SECRET=SECRET,
    AUTH_JWT_ALGORITHM="HS256",
)
PASSWORD = "secret-pass"
PHONE = "3f2a9c1e-7b4d-4e5f-9a8b-1c2d3e4f5a6b"
OTHER_PHONE = "9d8c7b6a-5f4e-4d3c-8b2a-1f0e9d8c7b6a"


def _mobile(device_id: str = PHONE, version: str = "1.2.0", platform: str = "ios"):
    return {
        "X-Kora-Client": f"mobile/{version} ({platform})",
        "X-Kora-Device-Id": device_id,
        "X-Kora-Device-Name": "iPhone 16",
    }


def _client() -> AuthenticatedTestAsyncClient:
    return AuthenticatedTestAsyncClient()


async def _member(role=OrganisationMembership.Role.AGENT):
    organisation = await factories.OrganisationFactory.create()
    user = await factories.UserFactory.create(password=PASSWORD)
    await factories.MembershipFactory.create(
        organisation=organisation, user=user, role=role
    )

    return user, organisation


async def _mobile_login(user, device_id: str = PHONE, client=None):
    return await (client or _client()).post(
        "/api/v1/auth/login",
        json={"email": user.email, "password": PASSWORD},
        headers=_mobile(device_id),
    )


# --- Client header and forced upgrade (MOB-BE-03) ---------------------------


@pytest.mark.parametrize(
    ("header", "kind", "version", "platform"),
    [
        ("mobile/1.4.2 (ios)", "mobile", "1.4.2", "ios"),
        ("mobile/2.0 (android)", "mobile", "2.0", "android"),
        ("mobile/1.4.2", "web", None, None),
        ("mobile/1.4.2 (windows)", "web", None, None),
        ("web/1.0 (ios)", "web", None, None),
        ("", "web", None, None),
        ("garbage", "web", None, None),
    ],
)
def test_parse_client_header(header, kind, version, platform):
    client = parse_client_header(header)
    assert (client.kind, client.version, client.platform) == (kind, version, platform)


@override_settings(
    MOBILE_MIN_VERSION={"ios": "1.3.0", "android": "1.0.0"},
    MOBILE_STORE_URLS={"ios": "https://apps.example/kora", "android": ""},
)
def test_upgrade_required_thresholds():
    assert upgrade_required(parse_client_header("mobile/1.2.9 (ios)")) == {
        "detail": "This version of the app is no longer supported. Please update.",
        "code": "upgrade_required",
        "min_version": "1.3.0",
        "store_url": "https://apps.example/kora",
    }

    assert upgrade_required(parse_client_header("mobile/1.3 (ios)")) is None
    assert upgrade_required(parse_client_header("mobile/1.10.0 (ios)")) is None
    assert upgrade_required(parse_client_header("mobile/0.9.0 (android)")) is not None
    assert upgrade_required(parse_client_header("")) is None


@override_settings(MOBILE_MIN_VERSION={"ios": "2.0.0", "android": "0.0.0"})
def test_middleware_answers_426_except_on_exempt_paths():
    calls = []

    def view(request):
        calls.append(request.client)

        from django.http import HttpResponse

        return HttpResponse("ok")

    middleware = ClientMiddleware(view)
    factory = RequestFactory()
    old = {"HTTP_X_KORA_CLIENT": "mobile/1.9.0 (ios)"}

    blocked = middleware(factory.get("/api/v1/auth/me", **old))
    assert blocked.status_code == 426
    assert b"upgrade_required" in blocked.content

    assert middleware(factory.get("/healthz", **old)).status_code == 200
    assert middleware(factory.get("/api/v1/mobile/config", **old)).status_code == 200
    web = middleware(factory.get("/api/v1/auth/me"))
    assert web.status_code == 200
    assert calls[-1].kind == "web"


# --- Token delivery (MOB-BE-10) ---------------------------------------------


@override_settings(**AUTH_SETTINGS)
async def test_mobile_login_returns_refresh_in_body_without_cookie(db):
    user, _ = await _member()
    response = await _mobile_login(user)
    assert response.status_code == 200
    body = response.json()
    assert body["access_token"]
    assert body["refresh_token"]
    assert 29 * 86400 < body["refresh_expires_in"] <= 30 * 86400
    assert "kora_refresh" not in response.cookies


@override_settings(**AUTH_SETTINGS)
async def test_web_login_still_uses_cookie_only(db):
    user, _ = await _member()
    response = await _client().post(
        "/api/v1/auth/login", json={"email": user.email, "password": PASSWORD}
    )
    assert response.status_code == 200
    assert response.json()["refresh_token"] is None
    assert response.cookies.get("kora_refresh")
    device = await DeviceSession.objects.aget(user=user)
    assert device.kind == DeviceSession.Kind.WEB


@override_settings(**AUTH_SETTINGS)
async def test_mobile_mfa_verify_returns_body_tokens(db):
    user, _ = await _member(role=OrganisationMembership.Role.OWNER)
    secret = await aenroll_totp(user)
    login = await _mobile_login(user)
    assert login.json()["mfa_required"] is True
    assert login.json()["refresh_token"] is None

    verified = await _client().post(
        "/api/v1/auth/mfa/verify",
        json={"temp_token": login.json()["temp_token"], "code": totp_code(secret)},
        headers=_mobile(),
    )

    assert verified.status_code == 200
    assert verified.json()["refresh_token"]
    assert "kora_refresh" not in verified.cookies


# --- Device sessions and refresh (MOB-BE-11) --------------------------------


@override_settings(**AUTH_SETTINGS)
async def test_mobile_refresh_rotates_with_body_token_and_device_id(db):
    user, _ = await _member()
    refresh = (await _mobile_login(user)).json()["refresh_token"]

    rotated = await _client().post(
        "/api/v1/auth/refresh",
        json={"refresh_token": refresh, "device_id": PHONE},
        headers=_mobile(),
    )

    assert rotated.status_code == 200
    new_refresh = rotated.json()["refresh_token"]
    assert new_refresh and new_refresh != refresh

    # The old token is spent; the device keeps one live session.
    replay = await _client().post(
        "/api/v1/auth/refresh",
        json={"refresh_token": refresh, "device_id": PHONE},
        headers=_mobile(),
    )

    assert replay.status_code == 401
    device = await DeviceSession.objects.aget(user=user)
    assert device.device_id == PHONE
    assert device.platform == "ios"
    assert device.name == "iPhone 16"
    assert device.revoked_at is None

    assert (
        await UserSessionToken.objects.filter(
            device_session=device, is_revoked=False
        ).acount()
        == 1
    )


@override_settings(**AUTH_SETTINGS)
async def test_refresh_from_another_device_revokes_the_family(db):
    user, organisation = await _member()
    refresh = (await _mobile_login(user)).json()["refresh_token"]

    stolen = await _client().post(
        "/api/v1/auth/refresh",
        json={"refresh_token": refresh, "device_id": OTHER_PHONE},
        headers=_mobile(OTHER_PHONE),
    )

    assert stolen.status_code == 401

    device = await DeviceSession.objects.aget(user=user)
    assert device.revoked_at is not None
    assert not await UserSessionToken.objects.filter(
        device_session=device, is_revoked=False
    ).aexists()

    assert await SecurityAuditEvent.objects.filter(
        organisation=organisation,
        action=SecurityAuditEvent.Action.SESSION_REVOKED,
        resource_id=str(device.id),
        payload__reason="device_mismatch",
    ).aexists()

    # The real phone is signed out too: its token's family is dead.
    real = await _client().post(
        "/api/v1/auth/refresh",
        json={"refresh_token": refresh, "device_id": PHONE},
        headers=_mobile(),
    )

    assert real.status_code == 401


@override_settings(**AUTH_SETTINGS)
async def test_mobile_token_without_device_id_is_rejected(db):
    user, _ = await _member()
    refresh = (await _mobile_login(user)).json()["refresh_token"]
    response = await _client().post(
        "/api/v1/auth/refresh", json={"refresh_token": refresh}
    )
    assert response.status_code == 401
    assert (await DeviceSession.objects.aget(user=user)).revoked_at is not None


@override_settings(**AUTH_SETTINGS, AUTH_MOBILE_SESSION_MAX_AGE_SECONDS=3600)
async def test_mobile_session_has_an_absolute_cap(db):
    user, _ = await _member()
    login = (await _mobile_login(user)).json()
    assert login["refresh_expires_in"] <= 3600

    await DeviceSession.objects.filter(user=user).aupdate(
        created_at=timezone.now() - timedelta(hours=2)
    )

    expired = await _client().post(
        "/api/v1/auth/refresh",
        json={"refresh_token": login["refresh_token"], "device_id": PHONE},
        headers=_mobile(),
    )

    assert expired.status_code == 401
    # The sign-out is kept, not rolled back with the refused refresh.
    device = await DeviceSession.objects.aget(user=user)
    assert device.revoked_at is not None
    assert not await UserSessionToken.objects.filter(
        user=user, is_revoked=False
    ).aexists()


@override_settings(**AUTH_SETTINGS)
async def test_second_login_on_the_same_phone_reuses_its_device(db):
    user, _ = await _member()
    await _mobile_login(user)
    await _mobile_login(user)
    assert await DeviceSession.objects.filter(user=user).acount() == 1


@override_settings(**AUTH_SETTINGS)
async def test_web_refresh_with_cookie_is_unchanged(db):
    user, _ = await _member()
    client = _client()
    await client.post(
        "/api/v1/auth/login", json={"email": user.email, "password": PASSWORD}
    )
    rotated = await client.post("/api/v1/auth/refresh")
    assert rotated.status_code == 200
    assert rotated.json()["refresh_token"] is None
    assert rotated.cookies.get("kora_refresh")


@override_settings(**AUTH_SETTINGS)
async def test_legacy_session_without_device_is_adopted_on_refresh(db):
    user, organisation = await _member()
    client = _client()
    await client.post(
        "/api/v1/auth/login", json={"email": user.email, "password": PASSWORD}
    )
    # Simulate a row issued before devices existed.
    await UserSessionToken.objects.filter(user=user).aupdate(device_session=None)
    await DeviceSession.objects.filter(user=user).adelete()

    rotated = await client.post("/api/v1/auth/refresh")
    assert rotated.status_code == 200
    assert await DeviceSession.objects.filter(
        user=user, organisation=organisation
    ).aexists()


# --- Devices list and revoke (MOB-BE-12) ------------------------------------


@override_settings(**AUTH_SETTINGS)
async def test_devices_lists_phone_and_browser_and_flags_this_one(db):
    user, _ = await _member()
    web = _client()
    web_login = await web.post(
        "/api/v1/auth/login",
        json={"email": user.email, "password": PASSWORD},
        headers={"User-Agent": "Mozilla/5.0 (Macintosh; Mac OS X) Chrome/131.0"},
    )

    phone = (await _mobile_login(user)).json()

    listed = await _client().get("/api/v1/auth/devices", token=phone["access_token"])
    assert listed.status_code == 200
    rows = listed.json()
    assert {row["platform"] for row in rows} == {"ios", "web"}
    current = [row for row in rows if row["current"]]
    assert len(current) == 1 and current[0]["platform"] == "ios"
    assert any(row["name"] == "Chrome on macOS" for row in rows)

    from_web = await _client().get(
        "/api/v1/auth/devices", token=web_login.json()["access_token"]
    )
    assert [r["platform"] for r in from_web.json() if r["current"]] == ["web"]


@override_settings(**AUTH_SETTINGS)
async def test_revoking_the_phone_from_web_kills_its_refresh(db):
    user, organisation = await _member()
    web = _client()
    web_access = (
        await web.post(
            "/api/v1/auth/login", json={"email": user.email, "password": PASSWORD}
        )
    ).json()["access_token"]

    phone = (await _mobile_login(user)).json()
    phone_device = await DeviceSession.objects.aget(user=user, kind="mobile")

    revoked = await _client().delete(
        f"/api/v1/auth/devices/{phone_device.id}", token=web_access
    )
    assert revoked.status_code == 204

    refresh = await _client().post(
        "/api/v1/auth/refresh",
        json={"refresh_token": phone["refresh_token"], "device_id": PHONE},
        headers=_mobile(),
    )

    assert refresh.status_code == 401
    listed = await _client().get("/api/v1/auth/devices", token=web_access)
    assert [row["platform"] for row in listed.json()] == ["web"]

    assert await SecurityAuditEvent.objects.filter(
        organisation=organisation,
        resource_id=str(phone_device.id),
        payload__reason="device_revoked",
    ).aexists()

    # The browser itself is still signed in.
    assert (await web.post("/api/v1/auth/refresh")).status_code == 200


@override_settings(**AUTH_SETTINGS)
async def test_mobile_refresh_ignores_a_web_cookie_in_the_same_jar(db):
    """A mobile request is judged on its body token only; a browser cookie riding
    along (shared cookie jar, test harness) must not refresh the phone."""

    user, _ = await _member()
    jar = _client()
    web_access = (
        await jar.post(
            "/api/v1/auth/login", json={"email": user.email, "password": PASSWORD}
        )
    ).json()["access_token"]

    phone = (await _mobile_login(user)).json()
    phone_device = await DeviceSession.objects.aget(user=user, kind="mobile")
    await _client().delete(f"/api/v1/auth/devices/{phone_device.id}", token=web_access)

    refresh = await jar.post(
        "/api/v1/auth/refresh",
        json={"refresh_token": phone["refresh_token"], "device_id": PHONE},
        headers=_mobile(),
    )

    assert jar.cookies.get("kora_refresh")  # the browser cookie was sent
    assert refresh.status_code == 401
    # ...and the browser session is untouched.
    assert (await jar.post("/api/v1/auth/refresh")).status_code == 200


@override_settings(**AUTH_SETTINGS)
async def test_cannot_revoke_another_users_device(db):
    user, _ = await _member()
    other, _ = await _member()
    await _mobile_login(other, device_id=OTHER_PHONE)
    other_device = await DeviceSession.objects.aget(user=other)
    access = (await _mobile_login(user)).json()["access_token"]

    response = await _client().delete(
        f"/api/v1/auth/devices/{other_device.id}", token=access
    )
    assert response.status_code == 404
    assert (await DeviceSession.objects.aget(id=other_device.id)).revoked_at is None
    bad = await _client().delete("/api/v1/auth/devices/not-a-uuid", token=access)
    assert bad.status_code == 404


@override_settings(**AUTH_SETTINGS)
async def test_mobile_logout_signs_out_only_that_device(db):
    user, _ = await _member()
    web = _client()
    await web.post(
        "/api/v1/auth/login", json={"email": user.email, "password": PASSWORD}
    )
    phone = (await _mobile_login(user)).json()

    out = await _client().post(
        "/api/v1/auth/logout",
        json={"refresh_token": phone["refresh_token"]},
        token=phone["access_token"],
        headers=_mobile(),
    )

    assert out.status_code == 200
    assert (
        await DeviceSession.objects.aget(user=user, kind="mobile")
    ).revoked_at is not None
    assert (await web.post("/api/v1/auth/refresh")).status_code == 200


@override_settings(**AUTH_SETTINGS)
async def test_password_change_signs_out_other_devices(db):
    user, _ = await _member()
    web = _client()
    await web.post(
        "/api/v1/auth/login", json={"email": user.email, "password": PASSWORD}
    )
    phone = (await _mobile_login(user)).json()

    changed = await _client().post(
        "/api/v1/auth/password",
        json={"current_password": PASSWORD, "new_password": "N3w-strong-passw0rd!"},
        token=phone["access_token"],
        headers=_mobile(),
    )

    assert changed.status_code == 200
    new_refresh = changed.json()["refresh_token"]
    assert new_refresh

    assert (await web.post("/api/v1/auth/refresh")).status_code == 401

    still = await _client().post(
        "/api/v1/auth/refresh",
        json={"refresh_token": new_refresh, "device_id": PHONE},
        headers=_mobile(),
    )

    assert still.status_code == 200

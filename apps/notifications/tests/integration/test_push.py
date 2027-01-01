"""Mobile push: registration, delivery, classes, guards (research/mobile M04)."""

from datetime import timedelta
from unittest import mock

import httpx
import pytest
from django.test import override_settings
from django.utils import timezone

from apps.identity.models import DeviceSession, OrganisationMembership
from apps.notifications.messaging.exceptions import InvalidPushToken, ProviderError
from apps.notifications.messaging.push.handlers.console import sent as push_sent
from apps.notifications.messaging.push.handlers.firebase_push import (
    fcm_message,
    token_is_dead,
)
from apps.notifications.models import (
    NotificationDispatch,
    NotificationInboxItem,
    NotificationPreference,
    NotificationRule,
    PushDevice,
)
from apps.notifications.services.delivery import push
from apps.notifications.services.delivery.dispatch import deliver_notification
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient

pytestmark = pytest.mark.integration

SECRET = "push-test-secret"
SETTINGS = dict(
    AUTH_JWT_SECRET=SECRET,
    AUTH_TOKEN_SECRET=SECRET,
    AUTH_JWT_ALGORITHM="HS256",
    PUSH_PROVIDER="console",
    PUSH_APP_ENVIRONMENT="development",
)
PASSWORD = "secret-pass"
PHONE = "3f2a9c1e-7b4d-4e5f-9a8b-1c2d3e4f5a6b"
TOKEN = "fcm-token-" + "a" * 40


@pytest.fixture(autouse=True)
def _clear():
    push_sent.clear()


def _mobile(device_id: str = PHONE, platform: str = "ios"):
    return {
        "X-Kora-Client": f"mobile/1.2.0 ({platform})",
        "X-Kora-Device-Id": device_id,
        "X-Kora-Device-Name": "iPhone 16",
    }


async def _member():
    organisation = await factories.OrganisationFactory.create()
    user = await factories.UserFactory.create(password=PASSWORD)
    await factories.MembershipFactory.create(
        organisation=organisation,
        user=user,
        role=OrganisationMembership.Role.SUPERVISOR,
    )

    return user, organisation


async def _phone(user, device_id: str = PHONE) -> str:
    response = await AuthenticatedTestAsyncClient().post(
        "/api/v1/auth/login",
        json={"email": user.email, "password": PASSWORD},
        headers=_mobile(device_id),
    )

    assert response.status_code == 200, response.content
    return response.json()["access_token"]


async def _register(
    access: str, device_id: str = PHONE, token: str = TOKEN, env="development"
):
    return await AuthenticatedTestAsyncClient().put(
        "/api/v1/notifications/devices",
        json={"token": token, "app_environment": env, "locale": "en-NG"},
        headers=_mobile(device_id),
        token=access,
    )


async def _item(
    user,
    organisation,
    *,
    severity=NotificationRule.Severity.URGENT,
    event="interaction.overflow",
    payload=None,
):
    rule = await NotificationRule.objects.acreate(
        organisation=organisation,
        event_type=event,
        severity=severity,
        channels=[],
        recipient={"kind": "user", "user_id": str(user.id)},
        title_template="Queue overflow",
        body_template="Customer Ada waited 9 minutes",
    )
    return await NotificationInboxItem.objects.acreate(
        organisation=organisation,
        user=user,
        rule=rule,
        title="Queue overflow",
        body="Customer Ada waited 9 minutes",
        payload=payload or {"interaction_id": "int-1", "event_type": event},
        expires_at=timezone.now() + timedelta(hours=1),
    )


# --- Registration (MOB-BE-30) ------------------------------------------------


@override_settings(**SETTINGS)
async def test_register_upserts_one_row_per_device_session(db):
    user, _org = await _member()
    access = await _phone(user)
    first = await _register(access)
    assert first.status_code == 200, first.content
    assert first.json()["platform"] == "ios"
    again = await _register(access, token=TOKEN + "-refreshed")
    assert again.json()["id"] == first.json()["id"]
    row = await PushDevice.objects.aget(user=user)
    assert row.token.endswith("-refreshed")
    assert row.locale == "en-NG" and row.app_version == "1.2.0"


@override_settings(**SETTINGS)
async def test_a_reinstall_with_the_same_token_disables_the_old_row(db):
    user, _org = await _member()
    await _register(await _phone(user))
    other = "9d8c7b6a-5f4e-4d3c-8b2a-1f0e9d8c7b6a"
    await _register(await _phone(user, other), device_id=other)
    rows = {r.enabled async for r in PushDevice.objects.filter(user=user)}
    assert rows == {True, False}


@override_settings(**SETTINGS)
async def test_ios_apns_token_is_swapped_for_an_fcm_token(db):
    user, _org = await _member()
    access = await _phone(user)
    response = await AuthenticatedTestAsyncClient().put(
        "/api/v1/notifications/devices",
        json={
            "token": "ab" * 32,
            "native_kind": "apns",
            "bundle_id": "cx.kora.app.dev",
            "app_environment": "development",
        },
        headers=_mobile(),
        token=access,
    )

    assert response.status_code == 200, response.content
    row = await PushDevice.objects.aget(user=user)
    assert row.token == "console-apns:" + "ab" * 32


def test_firebase_apns_import_reads_the_registration_token():
    from apps.notifications.messaging.push.handlers.firebase_push import (
        FirebasePushHandler,
    )

    reply = httpx.Response(
        200,
        json={"results": [{"status": "OK", "registration_token": "fcm-1"}]},
        request=httpx.Request("POST", "https://iid.googleapis.com"),
    )

    module = "apps.notifications.messaging.push.handlers.firebase_push"
    with (
        mock.patch(f"{module}._service_account", return_value={}),
        mock.patch(f"{module}._access_token", return_value="oauth"),
        mock.patch(f"{module}.post", return_value=reply) as post,
    ):
        token = FirebasePushHandler().import_apns_token(
            "ab" * 32, bundle_id="cx.kora.app", sandbox=False
        )

    assert token == "fcm-1"
    assert post.call_args.kwargs["json"]["apns_tokens"] == ["ab" * 32]
    assert post.call_args.kwargs["headers"]["access_token_auth"] == "true"


@override_settings(**SETTINGS)
async def test_web_clients_cannot_register(db):
    user, _org = await _member()
    login = await AuthenticatedTestAsyncClient().post(
        "/api/v1/auth/login", json={"email": user.email, "password": PASSWORD}
    )
    response = await AuthenticatedTestAsyncClient().put(
        "/api/v1/notifications/devices",
        json={"token": TOKEN, "app_environment": "development"},
        token=login.json()["access_token"],
    )

    assert response.status_code == 400


@override_settings(**SETTINGS)
async def test_logout_unregister_stops_pushes(db):
    user, organisation = await _member()
    access = await _phone(user)
    await _register(access)
    gone = await AuthenticatedTestAsyncClient().delete(
        "/api/v1/notifications/devices", headers=_mobile(), token=access
    )
    assert gone.status_code == 204
    item = await _item(user, organisation)
    assert await push.push_inbox_item(item, None) == "no-device"


@override_settings(**SETTINGS)
async def test_send_test_reaches_only_this_phone_and_is_rate_limited(db):
    user, _org = await _member()
    access = await _phone(user)
    await _register(access)
    client = AuthenticatedTestAsyncClient()
    first = await client.post(
        "/api/v1/notifications/devices/test", headers=_mobile(), token=access
    )
    assert first.status_code == 200 and first.json() == {
        "sent": 1,
        "provider": "console",
    }
    assert push_sent[-1][1].data["type"] == "push.test"
    second = await client.post(
        "/api/v1/notifications/devices/test", headers=_mobile(), token=access
    )
    assert second.status_code == 429


# --- Delivery (MOB-BE-31/32) ---------------------------------------------------


@override_settings(**SETTINGS)
async def test_delivery_sends_generic_text_with_ids_route_and_badge(db):
    user, organisation = await _member()
    await _register(await _phone(user))
    item = await _item(user, organisation)
    result = await deliver_notification(
        inbox_item_id=item.id, organisation_id=organisation.id
    )
    assert {"channel": "push", "status": "sent"}.items() <= result["results"][0].items()
    device, message = push_sent[-1]
    assert message.title == "Kora needs your attention" and message.body == ""
    assert "Ada" not in str(message.data)
    assert message.push_class == push.TIME_SENSITIVE
    assert message.data["route"] == "kora://app/interactions/int-1"
    assert message.data["id_interaction_id"] == "int-1"
    assert message.badge == 1 and message.collapse_key == f"inbox:{item.id}"
    assert 0 < message.ttl_seconds <= 3600
    row = await NotificationDispatch.objects.aget(inbox_item=item, channel="push")
    assert row.status == "sent" and row.provider == "console"


@override_settings(**SETTINGS)
async def test_lock_screen_details_opt_in_sends_the_real_text(db):
    user, organisation = await _member()
    await _register(await _phone(user))
    await NotificationPreference.objects.acreate(
        user=user, organisation=organisation, lock_screen_details=True
    )
    item = await _item(user, organisation)
    await deliver_notification(inbox_item_id=item.id, organisation_id=organisation.id)
    message = push_sent[-1][1]
    assert message.title == "Queue overflow" and "Ada" in message.body


@override_settings(**SETTINGS)
async def test_push_opt_out_is_skipped(db):
    user, organisation = await _member()
    await _register(await _phone(user))
    await NotificationPreference.objects.acreate(
        user=user, organisation=organisation, push_opt_out=True
    )
    item = await _item(user, organisation)
    await deliver_notification(inbox_item_id=item.id, organisation_id=organisation.id)
    row = await NotificationDispatch.objects.aget(inbox_item=item, channel="push")
    assert (row.status, row.provider) == ("skipped", "opt-out")
    assert not push_sent


@override_settings(**SETTINGS)
async def test_dev_guard_skips_production_builds(db):
    user, organisation = await _member()
    await _register(await _phone(user), env="production")
    item = await _item(user, organisation)
    assert await push.push_inbox_item(item, None) == "no-device"


@override_settings(**SETTINGS)
async def test_invalid_token_disables_the_device_and_transient_failures_back_off(db):
    user, organisation = await _member()
    await _register(await _phone(user))
    item = await _item(user, organisation)
    handler = (
        "apps.notifications.messaging.push.handlers.console.ConsolePushHandler.send"
    )
    with mock.patch(handler, side_effect=ProviderError("fcm 503")):
        for _ in range(push.MAX_TRANSIENT_FAILURES):
            result = await push.push_inbox_item(item, None)
            assert result.failed == 1

    assert await push.push_inbox_item(item, None) == "no-device"  # backing off
    await PushDevice.objects.filter(user=user).aupdate(
        last_failure_at=timezone.now() - push.BACKOFF - timedelta(minutes=1)
    )

    with mock.patch(handler, side_effect=InvalidPushToken("fcm 404")):
        result = await push.push_inbox_item(item, None)

    assert result.invalid == 1
    assert not (await PushDevice.objects.aget(user=user)).enabled


@override_settings(**SETTINGS)
async def test_transient_failure_fails_the_dispatch_for_retry(db):
    user, organisation = await _member()
    await _register(await _phone(user))
    item = await _item(user, organisation)
    handler = (
        "apps.notifications.messaging.push.handlers.console.ConsolePushHandler.send"
    )
    with (
        mock.patch(handler, side_effect=ProviderError("fcm 503")),
        pytest.raises(ProviderError),
    ):
        await deliver_notification(
            inbox_item_id=item.id, organisation_id=organisation.id
        )

    row = await NotificationDispatch.objects.aget(inbox_item=item, channel="push")
    assert row.status == "failed"


@override_settings(**SETTINGS)
async def test_revoking_the_phone_sends_a_silent_push_and_stops_alerts(db):
    user, organisation = await _member()
    access = await _phone(user)
    await _register(access)
    web = await AuthenticatedTestAsyncClient().post(
        "/api/v1/auth/login", json={"email": user.email, "password": PASSWORD}
    )
    phone = await DeviceSession.objects.aget(user=user, kind="mobile")
    revoked = await AuthenticatedTestAsyncClient().delete(
        f"/api/v1/auth/devices/{phone.id}", token=web.json()["access_token"]
    )
    assert revoked.status_code == 204
    message = push_sent[-1][1]
    assert message.data_only and message.data["type"] == "session.revoked"
    assert message.data["device_session_id"] == str(phone.id)
    item = await _item(user, organisation)
    assert await push.push_inbox_item(item, None) == "no-device"


@override_settings(**SETTINGS)
async def test_preferences_round_trip_push_fields_and_device_count(db):
    user, organisation = await _member()
    access = await _phone(user)
    await _register(access)
    client = AuthenticatedTestAsyncClient()
    base = f"/api/v1/{organisation.id}/notifications/preferences"
    got = (await client.get(base, headers=_mobile(), token=access)).json()
    assert got["push_devices"] == 1 and got["push_opt_out"] is False

    put = await client.put(
        base,
        json={"push_opt_out": True, "lock_screen_details": True},
        headers=_mobile(),
        token=access,
    )

    assert (
        put.json()["push_opt_out"] is True and put.json()["lock_screen_details"] is True
    )
    # Web's older form omits the push fields: they stay as they were.
    put = await client.put(
        base, json={"email_opt_out": True}, headers=_mobile(), token=access
    )
    assert put.json()["push_opt_out"] is True and put.json()["email_opt_out"] is True


# --- Classes and FCM message (MOB-PUSH-10, -21, -22, -30) -------------------------


def test_every_seeded_and_documented_type_is_classified():
    for event in (
        "interaction.overflow",
        "high_risk_action.pending_approval",
        "tool.enabled",
        "membership.invited",
        "billing.low_balance",
    ):
        assert push.CLASS_BY_TYPE[event] in push.CLASSES

    for severity in NotificationRule.Severity.values:
        assert push.classify("unknown.type", severity) in push.CLASSES


def _message(push_class=push.TIME_SENSITIVE, **extra):
    return push.PushMessage(
        title="T",
        body="B",
        data={"type": "x"},
        push_class=push_class,
        collapse_key="inbox:1",
        ttl_seconds=60,
        badge=3,
        category="ALERT",
        **extra,
    )


def test_fcm_message_maps_class_to_level_collapse_and_expiry_on_ios():
    body = fcm_message("tok", _message())
    aps = body["apns"]["payload"]["aps"]
    assert aps["interruption-level"] == "time-sensitive" and aps["badge"] == 3
    assert aps["category"] == "ALERT"
    assert body["apns"]["headers"]["apns-collapse-id"] == "inbox:1"
    assert body["notification"] == {"title": "T", "body": "B"}
    passive = fcm_message("tok", _message(push.PASSIVE))
    assert "sound" not in passive["apns"]["payload"]["aps"]


def test_android_visible_push_is_data_only_so_the_app_draws_its_buttons():
    body = fcm_message("tok", _message(), "android")
    assert "notification" not in body and "apns" not in body

    assert body["android"] == {
        "priority": "high",
        "collapse_key": "inbox:1",
        "ttl": "60s",
    }

    data = body["data"]
    assert data["title"] == "T" and data["message"] == "B"
    assert data["channelId"] == "urgent" and data["categoryId"] == "ALERT"
    assert data["tag"] == "inbox:1" and data["badge"] == "3"
    assert (
        fcm_message("tok", _message(push.PASSIVE), "android")["data"]["channelId"]
        == "digest"
    )


def test_silent_push_has_no_notification_block():
    body = fcm_message("tok", push.session_revoked_message("dvc-1"))
    assert "notification" not in body
    assert body["apns"]["payload"]["aps"] == {"content-available": 1}
    assert body["apns"]["headers"]["apns-push-type"] == "background"


@pytest.mark.parametrize(
    ("status", "json", "dead"),
    [
        (404, {}, True),
        (
            400,
            {"error": {"message": "The registration token is not a valid FCM token"}},
            True,
        ),
        (400, {"error": {"details": [{"errorCode": "UNREGISTERED"}]}}, True),
        (400, {"error": {"message": "Invalid android ttl"}}, False),
        (503, {"error": {"message": "Unavailable"}}, False),
    ],
)
def test_token_is_dead(status, json, dead):
    assert token_is_dead(httpx.Response(status, json=json)) is dead

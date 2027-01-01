"""M12: queue breach Live Activities on supervisors' iPhones
(research/mobile/sprints/M12, MOB-BE-34)."""

from datetime import timedelta
from unittest.mock import patch

import pytest
from asgiref.sync import sync_to_async
from django.test import override_settings
from django.utils import timezone

from apps.common.cache import cache
from apps.identity.models import DeviceSession, OrganisationMembership
from apps.interactions.models import InteractionAssignment
from apps.notifications.messaging.push.handlers.apns_live_activity import (
    live_activity_request,
)
from apps.notifications.models import (
    NotificationPreference,
    PushDevice,
    QueueLiveActivity,
)
from apps.notifications.services.delivery import live_activity
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient

pytestmark = [pytest.mark.integration, pytest.mark.django_db(transaction=True)]

SECRET = "m12-live-activity-secret-32-bytes"
SETTINGS = dict(
    AUTH_JWT_SECRET=SECRET,
    AUTH_TOKEN_SECRET=SECRET,
    AUTH_JWT_ALGORITHM="HS256",
    PUSH_PROVIDER="console",
    PUSH_APP_ENVIRONMENT="development",
)
PASSWORD = "secret-pass"
PHONE = "8d1e2f3a-4b5c-4d6e-8f7a-9b0c1d2e3f4a"
START_TOKEN = "push-to-start-" + "b" * 40


@pytest.fixture(autouse=True)
def _settings():
    with override_settings(**SETTINGS):
        yield


def _iphone(device_id=PHONE, platform="ios"):
    return {
        "X-Kora-Client": f"mobile/1.3.0 ({platform})",
        "X-Kora-Device-Id": device_id,
        "X-Kora-Device-Name": "iPhone 17",
    }


async def _supervisor(organisation, *, opted_in=True):
    user = await factories.UserFactory.create(password=PASSWORD)
    await factories.MembershipFactory.create(
        organisation=organisation,
        user=user,
        role=OrganisationMembership.Role.SUPERVISOR,
    )

    if opted_in:
        await NotificationPreference.objects.acreate(
            organisation=organisation, user=user, queue_live_activity=True
        )

    return user


async def _signed_in_iphone(user, platform="ios"):
    client = AuthenticatedTestAsyncClient()
    login = await client.post(
        "/api/v1/auth/login",
        json={"email": user.email, "password": PASSWORD},
        headers=_iphone(platform=platform),
    )

    assert login.status_code == 200, login.content
    access = login.json()["access_token"]
    response = await client.put(
        "/api/v1/notifications/devices",
        json={
            "token": START_TOKEN,
            "token_kind": "live_activity",
            "app_environment": "development",
            "locale": "en-NG",
        },
        headers=_iphone(platform=platform),
        token=access,
    )

    return access, response


async def _breaching_queue(organisation, contact_centre, channel_connection):
    queue = await factories.QueueFactory.create(
        organisation=organisation,
        contact_centre=contact_centre,
        name="Billing",
        max_wait_seconds=30,
    )

    interaction = await factories.InteractionFactory.create(
        organisation=organisation,
        contact_centre=contact_centre,
        channel_connection=channel_connection,
        queue=queue,
    )

    offer = await InteractionAssignment.objects.acreate(
        interaction=interaction,
        queue=queue,
        status=InteractionAssignment.Status.OFFERED,
    )

    await InteractionAssignment.objects.filter(pk=offer.pk).aupdate(
        created_at=timezone.now() - timedelta(minutes=2)
    )

    return queue, offer


class Sent:
    """Records Live Activity pushes instead of sending them."""

    def __init__(self):
        self.pushes = []

    def send(self, *, token, app_environment, body, priority):
        self.pushes.append({"token": token, "body": body, "priority": priority})
        return "test"

    @property
    def events(self):
        return [push["body"]["aps"]["event"] for push in self.pushes]


def _recording():
    sent = Sent()
    return sent, patch(
        "apps.notifications.services.delivery.live_activity.apns_live_activity.get_handler",
        return_value=sent,
    )


async def _clear_cooldowns():
    await sync_to_async(cache.clear)()


# --- Payloads ---------------------------------------------------------------------


def test_live_activity_request_targets_apples_live_activity_topic():
    url, headers, _ = live_activity_request(
        token="tok", app_environment="development", body={"aps": {}}, priority=5
    )
    assert url == "https://api.sandbox.push.apple.com/3/device/tok"
    assert headers["apns-push-type"] == "liveactivity"
    assert headers["apns-topic"] == "cx.kora.app.dev.push-type.liveactivity"
    assert headers["apns-priority"] == "5"

    url, headers, _ = live_activity_request(
        token="tok", app_environment="production", body={"aps": {}}
    )
    assert url.startswith("https://api.push.apple.com/")
    assert headers["apns-topic"] == "cx.kora.app.push-type.liveactivity"


def test_payloads_carry_only_aggregate_numbers():
    row = {
        "id": "q1",
        "name": "Billing",
        "waiting": 9,
        "oldest_wait_seconds": 310,
        "target_wait_seconds": 60,
        "service_level": 71,
        "abandoned_today": 2,
    }

    state = live_activity.content_state(row, breaching=True)
    assert state == {
        "waiting": 9,
        "oldestWaitSeconds": 310,
        "targetWaitSeconds": 60,
        "serviceLevel": 71,
        "breaching": True,
    }

    start = live_activity.start_payload("a1", "Billing", state, now=1000)["aps"]
    assert start["event"] == "start"
    assert start["attributes-type"] == "QueueActivityAttributes"
    assert start["attributes"] == {"activityId": "a1", "queueName": "Billing"}
    assert start["stale-date"] == 1000 + live_activity.STALE_SECONDS
    end = live_activity.end_payload(state, now=1000, dismiss_after=120)["aps"]
    assert (end["event"], end["dismissal-date"]) == ("end", 1120)


def test_end_conditions():
    now = timezone.now()
    breaching = {"oldest_wait_seconds": 90, "target_wait_seconds": 30}
    recovered = {"oldest_wait_seconds": None, "target_wait_seconds": 30}
    assert live_activity.end_reason(breaching, now, now) is None
    assert live_activity.end_reason(recovered, now, now) == "recovered"
    assert live_activity.end_reason(None, now, now) == "queue_gone"
    assert (
        live_activity.end_reason(breaching, now - timedelta(hours=8), now) == "timeout"
    )
    assert live_activity.end_reason(breaching, now, now, unwanted="opted_out") == (
        "opted_out"
    )


# --- Registration -----------------------------------------------------------------


async def test_iphone_registers_a_push_to_start_token(organisation):
    user = await _supervisor(organisation)
    _, response = await _signed_in_iphone(user)
    assert response.status_code == 200, response.content
    assert response.json()["token_kind"] == "live_activity"
    device = await PushDevice.objects.aget(user=user, token_kind="live_activity")
    assert device.token == START_TOKEN


async def test_android_cannot_register_a_live_activity_token(organisation):
    user = await _supervisor(organisation)
    _, response = await _signed_in_iphone(user, platform="android")
    assert response.status_code == 400


async def test_the_option_is_a_notification_preference(organisation):
    user = await _supervisor(organisation, opted_in=False)
    access, _ = await _signed_in_iphone(user)
    client = AuthenticatedTestAsyncClient()
    path = f"/api/v1/{organisation.id}/notifications/preferences"
    before = await client.get(path, headers=_iphone(), token=access)
    assert before.json()["queue_live_activity"] is False
    after = await client.put(
        path, json={"queue_live_activity": True}, headers=_iphone(), token=access
    )
    assert after.status_code == 200, after.content
    assert after.json()["queue_live_activity"] is True


# --- Lifecycle --------------------------------------------------------------------


async def test_a_breach_starts_updates_and_ends_the_activity(
    organisation, contact_centre, channel_connection
):
    await _clear_cooldowns()
    user = await _supervisor(organisation)
    access, _ = await _signed_in_iphone(user)
    queue, offer = await _breaching_queue(
        organisation, contact_centre, channel_connection
    )
    sent, recording = _recording()

    with recording:
        counts = await live_activity.sync_queue_activities()
        assert counts["started"] == 1
        # Already running: nothing new while it lasts.
        assert (await live_activity.sync_queue_activities())["started"] == 0

    activity = await QueueLiveActivity.objects.aget(queue=queue)
    assert sent.events == ["start"]
    assert sent.pushes[0]["token"] == START_TOKEN
    start = sent.pushes[0]["body"]["aps"]
    assert start["attributes"]["queueName"] == "Billing"
    assert start["content-state"]["waiting"] == 1

    # The phone started it and sends the activity's own update token.
    response = await AuthenticatedTestAsyncClient().post(
        f"/api/v1/notifications/live-activities/{activity.id}/token",
        json={"token": "update-token-" + "c" * 30},
        headers=_iphone(),
        token=access,
    )

    assert response.status_code == 200, response.content

    # A second customer waits: the numbers change, so one update goes out.
    second = await factories.InteractionFactory.create(
        organisation=organisation,
        contact_centre=contact_centre,
        channel_connection=channel_connection,
        queue=queue,
    )

    await InteractionAssignment.objects.acreate(
        interaction=second, queue=queue, status=InteractionAssignment.Status.OFFERED
    )
    await QueueLiveActivity.objects.filter(pk=activity.pk).aupdate(
        last_pushed_at=timezone.now() - timedelta(minutes=1)
    )

    with recording:
        assert (await live_activity.sync_queue_activities())["updated"] == 1

    update = sent.pushes[-1]
    assert update["body"]["aps"]["event"] == "update"
    assert update["body"]["aps"]["content-state"]["waiting"] == 2
    assert update["token"].startswith("update-token-")

    # Both customers are answered: the queue recovers and the activity ends.
    await InteractionAssignment.objects.filter(queue=queue).aupdate(
        status=InteractionAssignment.Status.ACCEPTED, assigned_at=timezone.now()
    )

    with recording:
        assert (await live_activity.sync_queue_activities())["ended"] == 1

    end = sent.pushes[-1]["body"]["aps"]
    assert end["event"] == "end"
    assert end["content-state"]["breaching"] is False
    await activity.arefresh_from_db()
    assert (activity.status, activity.end_reason) == ("ended", "recovered")


async def test_an_activity_ends_after_eight_hours(
    organisation, contact_centre, channel_connection
):
    await _clear_cooldowns()
    user = await _supervisor(organisation)
    await _signed_in_iphone(user)
    queue, _ = await _breaching_queue(organisation, contact_centre, channel_connection)
    sent, recording = _recording()
    with recording:
        await live_activity.sync_queue_activities()
        await QueueLiveActivity.objects.filter(queue=queue).aupdate(
            created_at=timezone.now() - timedelta(hours=8, minutes=1)
        )
        assert (await live_activity.sync_queue_activities())["ended"] == 1

    activity = await QueueLiveActivity.objects.aget(queue=queue)
    assert activity.end_reason == "timeout"


async def test_signing_out_ends_the_activity(
    organisation, contact_centre, channel_connection
):
    await _clear_cooldowns()
    user = await _supervisor(organisation)
    await _signed_in_iphone(user)
    queue, _ = await _breaching_queue(organisation, contact_centre, channel_connection)
    sent, recording = _recording()
    with recording:
        await live_activity.sync_queue_activities()
        await DeviceSession.objects.filter(user=user).aupdate(revoked_at=timezone.now())
        assert (await live_activity.sync_queue_activities())["ended"] == 1

    activity = await QueueLiveActivity.objects.aget(queue=queue)
    assert activity.end_reason == "signed_out"


async def test_only_opted_in_supervisors_get_one(
    organisation, contact_centre, channel_connection
):
    await _clear_cooldowns()
    not_opted = await _supervisor(organisation, opted_in=False)
    await _signed_in_iphone(not_opted)
    await _breaching_queue(organisation, contact_centre, channel_connection)
    sent, recording = _recording()
    with recording:
        assert (await live_activity.sync_queue_activities())["started"] == 0

    assert sent.pushes == []


async def test_a_dismissed_activity_does_not_restart_for_the_same_breach(
    organisation, contact_centre, channel_connection
):
    await _clear_cooldowns()
    user = await _supervisor(organisation)
    access, _ = await _signed_in_iphone(user)
    queue, _ = await _breaching_queue(organisation, contact_centre, channel_connection)
    sent, recording = _recording()
    with recording:
        await live_activity.sync_queue_activities()

    activity = await QueueLiveActivity.objects.aget(queue=queue)

    response = await AuthenticatedTestAsyncClient().post(
        f"/api/v1/notifications/live-activities/{activity.id}/end",
        headers=_iphone(),
        token=access,
    )

    assert response.status_code == 200, response.content
    assert response.json()["status"] == "ended"

    with recording:
        assert (await live_activity.sync_queue_activities())["started"] == 0

    assert sent.events == ["start"]


async def test_another_person_cannot_touch_my_activity(
    organisation, contact_centre, channel_connection
):
    await _clear_cooldowns()
    owner_of_it = await _supervisor(organisation)
    await _signed_in_iphone(owner_of_it)
    queue, _ = await _breaching_queue(organisation, contact_centre, channel_connection)
    _, recording = _recording()
    with recording:
        await live_activity.sync_queue_activities()

    activity = await QueueLiveActivity.objects.aget(queue=queue)

    someone_else = await factories.UserFactory.create(password=PASSWORD)
    await factories.MembershipFactory.create(
        organisation=organisation,
        user=someone_else,
        role=OrganisationMembership.Role.SUPERVISOR,
    )

    login = await AuthenticatedTestAsyncClient().post(
        "/api/v1/auth/login",
        json={"email": someone_else.email, "password": PASSWORD},
        headers=_iphone(device_id="0b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e"),
    )

    response = await AuthenticatedTestAsyncClient().post(
        f"/api/v1/notifications/live-activities/{activity.id}/end",
        headers=_iphone(device_id="0b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e"),
        token=login.json()["access_token"],
    )

    assert response.status_code == 404

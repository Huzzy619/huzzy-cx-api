"""M08: voice offers ring phones as real calls (research/mobile/sprints/M08).

Ring fan-out (APNs VoIP to iPhones, FCM data to Android, a notification when an
iPhone has no VoIP token), delivery acknowledgements, cancellation when the
offer closes, the unreachable fallback, and the APNs VoIP sender.
"""

from unittest import mock

import httpx
import pytest
from django.test import override_settings

from apps.identity.models import OrganisationMembership
from apps.interactions.models import Interaction, InteractionAssignment
from apps.notifications.messaging.exceptions import InvalidPushToken, ProviderError
from apps.notifications.messaging.push.handlers import apns_voip
from apps.notifications.messaging.push.handlers.console import sent as push_sent
from apps.notifications.messaging.push.handlers.firebase_push import fcm_message
from apps.notifications.models import NotificationInboxItem
from apps.notifications.services.delivery import push
from apps.routing import rings
from apps.routing.models import RingAttempt
from apps.routing.services import request_human_handoff
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient

pytestmark = [pytest.mark.integration, pytest.mark.django_db(transaction=True)]

SECRET = "m08-ringing-secret-32-bytes-long!!"
SETTINGS = dict(
    AUTH_JWT_SECRET=SECRET,
    AUTH_TOKEN_SECRET=SECRET,
    AUTH_JWT_ALGORITHM="HS256",
    PUSH_PROVIDER="console",
    PUSH_APP_ENVIRONMENT="development",
    APNS_AUTH_KEY="",
    AGENT_PRESENCE_TTL_SECONDS=60,
    MOBILE_PRESENCE_TTL_SECONDS=1800,
    RING_ACK_SECONDS=8,
)
PASSWORD = "secret-pass"
IPHONE = "6a1d2c3b-4e5f-4a6b-8c7d-9e0f1a2b3c01"
ANDROID = "6a1d2c3b-4e5f-4a6b-8c7d-9e0f1a2b3c02"


@pytest.fixture(autouse=True)
def _env():
    push_sent.clear()
    with (
        override_settings(**SETTINGS),
        mock.patch(
            "workers.interaction_tasks.check_ring_delivered.apply_async"
        ) as task,
    ):
        yield task


def _headers(device_id: str, platform: str) -> dict:
    return {
        "X-Kora-Client": f"mobile/1.3.0 ({platform})",
        "X-Kora-Device-Id": device_id,
        "X-Kora-Device-Name": "Test phone",
    }


async def _agent(organisation, queue):
    user = await factories.UserFactory.create(password=PASSWORD)
    membership = await factories.MembershipFactory.create(
        organisation=organisation, user=user, role=OrganisationMembership.Role.AGENT
    )
    agent = await factories.AgentProfileFactory.create(
        organisation=organisation, membership=membership
    )
    await factories.AgentQueueMembershipFactory.create(
        organisation=organisation, agent=agent, queue=queue
    )

    return user, agent


async def _available_phone(
    user, organisation, *, device_id=IPHONE, platform="ios", voip=True
) -> AuthenticatedTestAsyncClient:
    """Sign in on a phone, register its push tokens and go Available."""

    headers = _headers(device_id, platform)
    login = await AuthenticatedTestAsyncClient().post(
        "/api/v1/auth/login",
        json={"email": user.email, "password": PASSWORD},
        headers=headers,
    )

    assert login.status_code == 200, login.content
    phone = AuthenticatedTestAsyncClient(token=login.json()["access_token"])

    tokens = [{"token": f"fcm-{device_id}", "token_kind": "fcm"}]

    if voip:
        tokens.append({"token": f"voip-{device_id}", "token_kind": "apns_voip"})

    for token in tokens:
        registered = await phone.put(
            "/api/v1/notifications/devices",
            json={**token, "app_environment": "development"},
            headers=headers,
        )
        assert registered.status_code == 200, registered.content

    presence = await phone.put(
        f"/api/v1/{organisation.id}/agents/presence",
        json={"status": "available"},
        headers=headers,
    )

    assert presence.status_code == 200, presence.content

    return phone


@pytest.fixture
def queue(db, organisation, contact_centre):
    return factories.QueueFactory(
        organisation=organisation, contact_centre=contact_centre, name="Tier 2"
    )


async def _voice_offer(organisation, contact_centre, channel_connection, queue):
    interaction = await factories.InteractionFactory.create(
        organisation=organisation,
        contact_centre=contact_centre,
        channel_connection=channel_connection,
        channel=Interaction.Channel.VOICE,
    )

    outcome = await request_human_handoff(interaction=interaction, queue_id=queue.id)
    return interaction, await InteractionAssignment.objects.aget(
        pk=outcome.assignment_id
    )


def _sent(kind: str) -> list:
    return [message for _device, message in push_sent if message.data["type"] == kind]


# --- Ringing ----------------------------------------------------------------------


async def test_an_iphone_rings_by_voip_push_with_everything_the_call_screen_needs(
    db, organisation, contact_centre, channel_connection, queue, _env
):
    user, _agent_profile = await _agent(organisation, queue)
    await _available_phone(user, organisation)

    _interaction, assignment = await _voice_offer(
        organisation, contact_centre, channel_connection, queue
    )

    ring = await RingAttempt.objects.aget(assignment=assignment)
    assert ring.transport == RingAttempt.Transport.VOIP
    assert ring.outcome == RingAttempt.Outcome.RINGING
    [(device, message)] = list(push_sent)
    assert device.token_kind == "apns_voip"
    assert message.data["type"] == "call.ring"
    assert message.data["ring_id"] == str(ring.pk)
    assert message.data["caller"] == "Kora · Tier 2"
    assert message.data["id_assignment_id"] == str(assignment.pk)
    # The unreachable check is scheduled RING_ACK_SECONDS later.
    _env.assert_called_once_with(args=[str(assignment.pk)], countdown=8)


async def test_an_android_phone_rings_by_high_priority_fcm_data(
    db, organisation, contact_centre, channel_connection, queue
):
    user, _agent_profile = await _agent(organisation, queue)
    await _available_phone(
        user, organisation, device_id=ANDROID, platform="android", voip=False
    )

    await _voice_offer(organisation, contact_centre, channel_connection, queue)

    [(device, message)] = list(push_sent)
    assert device.token_kind == "fcm"
    assert message.data["type"] == "call.ring"
    body = fcm_message(device.token, message, "android")
    assert body["android"]["priority"] == "high"
    assert "notification" not in body


async def test_an_iphone_without_callkit_gets_a_notification_instead(
    db, organisation, contact_centre, channel_connection, queue
):
    user, _agent_profile = await _agent(organisation, queue)
    await _available_phone(user, organisation, voip=False)

    _interaction, assignment = await _voice_offer(
        organisation, contact_centre, channel_connection, queue
    )

    ring = await RingAttempt.objects.aget(assignment=assignment)
    assert ring.transport == RingAttempt.Transport.ALERT
    [message] = _sent("offer.created")
    assert message.title == "New call escalation · Tier 2"


async def test_a_digital_offer_never_rings(
    db, organisation, contact_centre, channel_connection, queue
):
    user, _agent_profile = await _agent(organisation, queue)
    await _available_phone(user, organisation)

    interaction = await factories.InteractionFactory.create(
        organisation=organisation,
        contact_centre=contact_centre,
        channel_connection=channel_connection,
        channel=Interaction.Channel.WHATSAPP,
    )

    await request_human_handoff(interaction=interaction, queue_id=queue.id)

    assert not await RingAttempt.objects.aexists()
    assert _sent("call.ring") == []


# --- Delivered --------------------------------------------------------------------


async def test_the_phone_acknowledges_the_ring_and_no_one_else_can(
    db, organisation, contact_centre, channel_connection, queue
):
    user, _agent_profile = await _agent(organisation, queue)
    phone = await _available_phone(user, organisation)
    _interaction, assignment = await _voice_offer(
        organisation, contact_centre, channel_connection, queue
    )
    ring = await RingAttempt.objects.aget(assignment=assignment)
    url = f"/api/v1/{organisation.id}/workspace/rings/{ring.pk}/delivered"

    stranger, _other = await _agent(organisation, queue)
    other_phone = await _available_phone(
        stranger, organisation, device_id=ANDROID, platform="android", voip=False
    )
    assert (await other_phone.post(url)).status_code == 404

    response = await phone.post(url)

    assert response.status_code == 204
    await ring.arefresh_from_db()
    assert ring.delivered_at is not None
    assert ring.latency_ms is not None and ring.latency_ms >= 0


# --- Offer closed -----------------------------------------------------------------


async def test_answering_on_one_phone_stops_the_other_ringing(
    db, organisation, contact_centre, channel_connection, queue
):
    user, _agent_profile = await _agent(organisation, queue)
    iphone = await _available_phone(user, organisation)
    await _available_phone(
        user, organisation, device_id=ANDROID, platform="android", voip=False
    )
    _interaction, assignment = await _voice_offer(
        organisation, contact_centre, channel_connection, queue
    )
    push_sent.clear()

    accepted = await iphone.post(
        f"/api/v1/{organisation.id}/workspace/offers/{assignment.pk}/accept",
        headers={**_headers(IPHONE, "ios"), "Idempotency-Key": "ring-accept"},
    )

    assert accepted.status_code == 200, accepted.content
    outcomes = {
        ring.platform: ring.outcome
        async for ring in RingAttempt.objects.filter(assignment=assignment)
    }
    assert outcomes == {"ios": "answered", "android": "answered_elsewhere"}
    # Only the Android phone gets the stop, and never as a VoIP push.
    [(device, message)] = [
        (d, m) for d, m in push_sent if m.data["type"] == "call.ring_cancelled"
    ]
    assert device.platform == "android" and device.token_kind == "fcm"
    assert message.data["reason"] == "accepted"


async def test_declining_tells_open_screens_to_stop_ringing(
    db, organisation, contact_centre, channel_connection, queue
):
    user, _agent_profile = await _agent(organisation, queue)
    await _available_phone(user, organisation)
    _interaction, assignment = await _voice_offer(
        organisation, contact_centre, channel_connection, queue
    )

    with mock.patch("apps.routing.screen_pop.publish_workspace_frame") as frame:
        await rings.on_offer_closed(assignment, reason="declined")

    payload = frame.call_args.kwargs["payload"]
    assert frame.call_args.kwargs["frame"] == "call.ring_cancelled"

    assert payload == {
        "assignment_id": str(assignment.pk),
        "interaction_id": str(assignment.interaction_id),
        "reason": "declined",
        "answered_on": None,
    }


# --- Unreachable ------------------------------------------------------------------


async def test_a_ring_no_phone_shows_moves_the_offer_on_and_leaves_a_notice(
    db, organisation, contact_centre, channel_connection, queue
):
    user, _agent_profile = await _agent(organisation, queue)
    await _available_phone(user, organisation)
    _interaction, assignment = await _voice_offer(
        organisation, contact_centre, channel_connection, queue
    )

    decision = await rings.check_delivered(assignment.pk)

    assert decision == "unreachable"
    await assignment.arefresh_from_db()
    assert assignment.status == InteractionAssignment.Status.TIMED_OUT
    ring = await RingAttempt.objects.aget(assignment=assignment)
    assert ring.outcome == RingAttempt.Outcome.UNREACHABLE
    notice = await NotificationInboxItem.objects.aget(user=user)
    assert notice.title == "Missed call while unreachable"
    assert notice.payload["event_type"] == "ring.unreachable"


async def test_a_delivered_ring_keeps_the_offer(
    db, organisation, contact_centre, channel_connection, queue
):
    user, _agent_profile = await _agent(organisation, queue)
    await _available_phone(user, organisation)
    _interaction, assignment = await _voice_offer(
        organisation, contact_centre, channel_connection, queue
    )
    ring = await RingAttempt.objects.aget(assignment=assignment)
    await rings.mark_delivered(ring_id=ring.pk, user_id=user.pk)

    assert await rings.check_delivered(assignment.pk) == "delivered"
    await assignment.arefresh_from_db()
    assert assignment.status == InteractionAssignment.Status.OFFERED


# --- Registration and the APNs sender ---------------------------------------------


async def test_only_iphones_register_voip_tokens(db, organisation, queue):
    user, _agent_profile = await _agent(organisation, queue)
    headers = _headers(ANDROID, "android")
    login = await AuthenticatedTestAsyncClient().post(
        "/api/v1/auth/login",
        json={"email": user.email, "password": PASSWORD},
        headers=headers,
    )

    phone = AuthenticatedTestAsyncClient(token=login.json()["access_token"])

    response = await phone.put(
        "/api/v1/notifications/devices",
        json={
            "token": "voip-" + "a" * 40,
            "token_kind": "apns_voip",
            "app_environment": "development",
        },
        headers=headers,
    )

    assert response.status_code == 400


def _device(environment="development"):
    return mock.Mock(token="abc123", app_environment=environment)


def _ring():
    return push.PushMessage(
        title="",
        body="",
        data={"type": "call.ring", "ring_id": "r1"},
        push_class=push.RING,
        data_only=True,
        ttl_seconds=30,
    )


def test_voip_requests_use_the_voip_topic_and_the_right_gateway():
    url, headers, body = apns_voip.voip_request(_device("development"), _ring())
    assert url == "https://api.sandbox.push.apple.com/3/device/abc123"
    assert headers["apns-topic"] == "cx.kora.app.dev.voip"
    assert headers["apns-push-type"] == "voip"
    assert headers["apns-priority"] == "10"
    assert body == {"aps": {}, "type": "call.ring", "ring_id": "r1"}

    url, headers, _body = apns_voip.voip_request(_device("production"), _ring())
    assert url.startswith("https://api.push.apple.com/")
    assert headers["apns-topic"] == "cx.kora.app.voip"


@pytest.mark.parametrize(
    ("status", "reason", "error"),
    [
        (410, "Unregistered", InvalidPushToken),
        (400, "BadDeviceToken", InvalidPushToken),
        (500, "InternalServerError", ProviderError),
    ],
)
def test_the_voip_sender_maps_apple_errors(status, reason, error):
    response = httpx.Response(status, json={"reason": reason})
    with (
        mock.patch.object(apns_voip, "_provider_token", return_value="t"),
        mock.patch.object(httpx.Client, "post", return_value=response),
        pytest.raises(error),
    ):
        apns_voip.ApnsVoipHandler().send(_device(), _ring())


def test_the_voip_sender_returns_the_apns_id_on_success():
    response = httpx.Response(200, headers={"apns-id": "id-1"})
    with (
        mock.patch.object(apns_voip, "_provider_token", return_value="t"),
        mock.patch.object(httpx.Client, "post", return_value=response),
    ):
        assert apns_voip.ApnsVoipHandler().send(_device(), _ring()) == "id-1"

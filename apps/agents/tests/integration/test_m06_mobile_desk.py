"""M06: the agent desk on a phone (research/mobile/sprints/M06).

Ring surfaces and the phone presence lease, offer pushes with Accept / Decline
and their replacement, the ``offer.expired`` frame, idempotent accept, and
outbound attachments.
"""

from datetime import timedelta
from unittest import mock

import pytest
from django.conf import settings
from django.test import override_settings

from apps.agents.surfaces import phone_lease_seconds
from apps.identity.models import OrganisationMembership
from apps.interactions.models import Interaction, InteractionAssignment
from apps.messaging.models import (
    ConversationSession,
    MessageAsset,
    MessagingChannel,
)
from apps.messaging.services.attachments.desk_uploads import sniff
from apps.notifications.messaging.push.handlers.console import sent as push_sent
from apps.routing.services import request_human_handoff, timeout_assignment
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient

pytestmark = [pytest.mark.integration, pytest.mark.django_db(transaction=True)]

SECRET = "m06-mobile-desk-secret-32-bytes-long"
SETTINGS = dict(
    AUTH_JWT_SECRET=SECRET,
    AUTH_TOKEN_SECRET=SECRET,
    AUTH_JWT_ALGORITHM="HS256",
    PUSH_PROVIDER="console",
    PUSH_APP_ENVIRONMENT="development",
    AGENT_PRESENCE_TTL_SECONDS=60,
    MOBILE_PRESENCE_TTL_SECONDS=1800,
)
PASSWORD = "secret-pass"
PHONE = "6a1d2c3b-4e5f-4a6b-8c7d-9e0f1a2b3c4d"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
PDF = b"%PDF-1.7\n" + b"0" * 64


@pytest.fixture(autouse=True)
def _env():
    push_sent.clear()
    with (
        override_settings(**SETTINGS),
        mock.patch(
            "apps.agents.services.desk_messaging.require_plan_entitlement",
            return_value=None,
        ),
        mock.patch(
            "apps.messaging.services.attachments.desk_uploads._put", return_value=None
        ),
    ):
        yield


def _mobile(device_id: str = PHONE):
    return {
        "X-Kora-Client": "mobile/1.2.0 (ios)",
        "X-Kora-Device-Id": device_id,
        "X-Kora-Device-Name": "iPhone 16",
    }


async def _agent(organisation, queue):
    user = await factories.UserFactory.create(password=PASSWORD)
    membership = await factories.MembershipFactory.create(
        organisation=organisation,
        user=user,
        role=OrganisationMembership.Role.AGENT,
    )

    agent = await factories.AgentProfileFactory.create(
        organisation=organisation, membership=membership
    )
    await factories.AgentQueueMembershipFactory.create(
        organisation=organisation, agent=agent, queue=queue
    )

    return user, agent


async def _phone(user, *, register=True) -> AuthenticatedTestAsyncClient:
    response = await AuthenticatedTestAsyncClient().post(
        "/api/v1/auth/login",
        json={"email": user.email, "password": PASSWORD},
        headers=_mobile(),
    )

    assert response.status_code == 200, response.content
    access = response.json()["access_token"]
    client = AuthenticatedTestAsyncClient(token=access)

    if register:
        registered = await client.put(
            "/api/v1/notifications/devices",
            json={"token": "fcm-" + "b" * 40, "app_environment": "development"},
            headers=_mobile(),
        )
        assert registered.status_code == 200, registered.content

    return client


async def _available(client, organisation):
    response = await client.put(
        f"/api/v1/{organisation.id}/agents/presence",
        json={"status": "available"},
        headers=_mobile(),
    )

    assert response.status_code == 200, response.content
    return response.json()


@pytest.fixture
def queue(db, organisation, contact_centre):
    return factories.QueueFactory(
        organisation=organisation, contact_centre=contact_centre, name="Tier 2"
    )


async def _whatsapp(organisation, contact_centre, channel_connection, **extra):
    return await factories.InteractionFactory.create(
        organisation=organisation,
        contact_centre=contact_centre,
        channel_connection=channel_connection,
        channel=Interaction.Channel.WHATSAPP,
        **extra,
    )


async def test_phone_presence_lists_itself_as_a_ringing_surface_with_a_long_lease(
    db, organisation, queue
):
    user, agent = await _agent(organisation, queue)
    phone = await _phone(user)

    body = await _available(phone, organisation)

    assert body["status"] == "available"
    [surface] = body["surfaces"]
    assert surface["kind"] == "mobile" and surface["push"] is True
    assert surface["current"] is True and surface["name"] == "iPhone 16"
    lease = await phone_lease_seconds(
        organisation_id=organisation.id, agent_id=agent.id
    )
    assert lease > settings.AGENT_PRESENCE_TTL_SECONDS


async def test_phone_without_push_gets_the_normal_lease(db, organisation, queue):
    user, agent = await _agent(organisation, queue)
    phone = await _phone(user, register=False)

    [surface] = (await _available(phone, organisation))["surfaces"]

    assert surface["push"] is False
    assert (
        await phone_lease_seconds(organisation_id=organisation.id, agent_id=agent.id)
        == 0
    )


async def test_offline_clears_every_surface(db, organisation, queue):
    user, agent = await _agent(organisation, queue)
    phone = await _phone(user)
    await _available(phone, organisation)

    response = await phone.put(
        f"/api/v1/{organisation.id}/agents/presence",
        json={"status": "offline"},
        headers=_mobile(),
    )

    assert response.json()["surfaces"] == []
    assert (
        await phone_lease_seconds(organisation_id=organisation.id, agent_id=agent.id)
        == 0
    )


async def test_digital_offer_pushes_accept_decline_with_generic_text(
    db, organisation, contact_centre, channel_connection, queue
):
    user, agent = await _agent(organisation, queue)
    phone = await _phone(user)
    await _available(phone, organisation)
    interaction = await _whatsapp(organisation, contact_centre, channel_connection)

    outcome = await request_human_handoff(interaction=interaction, queue_id=queue.id)

    assert outcome.status == "AGENT_RESERVED"
    [(_device, message)] = list(push_sent)
    assert message.category == "OFFER_DIGITAL"
    assert message.push_class == "time_sensitive"
    assert message.title == "New WhatsApp escalation · Tier 2"
    assert message.body == ""  # lock-screen details are off by default
    assert message.collapse_key == f"offer:{outcome.assignment_id}"
    assert message.data["id_assignment_id"] == str(outcome.assignment_id)
    assert message.data["id_interaction_id"] == str(interaction.id)
    assert 0 < message.ttl_seconds <= settings.OFFER_TIMEOUT_SECONDS


async def test_voice_offers_ring_instead_of_the_digital_push(
    db, organisation, contact_centre, channel_connection, queue
):
    """M08: voice offers go through the ring path (apps.routing.rings). This iPhone has
    no VoIP token, so its ring is the notification fallback."""

    from apps.routing.models import RingAttempt

    user, _agent_profile = await _agent(organisation, queue)
    await _available(await _phone(user), organisation)

    interaction = await factories.InteractionFactory.create(
        organisation=organisation,
        contact_centre=contact_centre,
        channel_connection=channel_connection,
        channel=Interaction.Channel.VOICE,
    )

    with mock.patch("workers.interaction_tasks.check_ring_delivered.apply_async"):
        await request_human_handoff(interaction=interaction, queue_id=queue.id)

    ring = await RingAttempt.objects.aget()
    assert ring.transport == RingAttempt.Transport.ALERT
    assert [message.data["type"] for _device, message in push_sent] == ["offer.created"]


async def test_expiry_sends_offer_expired_frame_and_replaces_the_banner(
    db, organisation, contact_centre, channel_connection, queue
):
    user, _agent_profile = await _agent(organisation, queue)
    await _available(await _phone(user), organisation)
    interaction = await _whatsapp(organisation, contact_centre, channel_connection)
    outcome = await request_human_handoff(interaction=interaction, queue_id=queue.id)
    assignment = await InteractionAssignment.objects.aget(pk=outcome.assignment_id)
    push_sent.clear()

    with mock.patch(
        "apps.routing.services.publish_workspace_frame", new=mock.AsyncMock()
    ) as frame:
        await timeout_assignment(assignment=assignment)

    frames = [call.kwargs["frame"] for call in frame.await_args_list]
    assert frames == ["offer.expired"]
    [(_device, replacement)] = list(push_sent)
    assert replacement.collapse_key == f"offer:{assignment.id}"
    assert replacement.data["type"] == "offer.closed"
    assert replacement.data["reason"] == "expired"
    assert replacement.push_class == "passive"


async def test_accept_is_idempotent_and_skips_the_accepting_phone(
    db, organisation, contact_centre, channel_connection, queue
):
    user, agent = await _agent(organisation, queue)
    phone = await _phone(user)
    await _available(phone, organisation)
    interaction = await _whatsapp(organisation, contact_centre, channel_connection)
    outcome = await request_human_handoff(interaction=interaction, queue_id=queue.id)
    push_sent.clear()
    url = f"/api/v1/{organisation.id}/workspace/offers/{outcome.assignment_id}/accept"

    first = await phone.post(url, headers=_mobile())
    again = await phone.post(url, headers=_mobile())

    assert first.status_code == 200, first.content
    assert again.status_code == 200, again.content
    assert first.json()["interaction_id"] == again.json()["interaction_id"]
    # The phone that accepted gets no "accepted" banner of its own.
    assert list(push_sent) == []
    await interaction.arefresh_from_db()
    assert interaction.assigned_agent_id == agent.id


def test_sniff_trusts_bytes_not_names():
    assert sniff(PNG) == "image/png"
    assert sniff(PDF) == "application/pdf"
    assert sniff(b"\xff\xd8\xff\xe0rest") == "image/jpeg"
    assert sniff(b"GIF89a") is None
    assert sniff(b"<html>") is None


async def _simulated_thread(organisation, contact_centre, channel_connection):
    channel = await MessagingChannel.objects.acreate(
        organisation=organisation,
        contact_centre=contact_centre,
        channel_connection=channel_connection,
        channel_type=MessagingChannel.ChannelType.WHATSAPP,
        provider_type=MessagingChannel.ProviderType.META_CLOUD,
        name="WA",
        status=MessagingChannel.Status.ACTIVE,
    )

    interaction = await _whatsapp(
        organisation,
        contact_centre,
        channel_connection,
        status=Interaction.Status.IN_PROGRESS,
        from_number="+2348000000001",
        customer_ref="+2348000000001",
        is_simulation=True,
        metadata={"messaging_channel_id": str(channel.id)},
    )

    from django.utils import timezone

    now = timezone.now()
    await ConversationSession.objects.acreate(
        organisation=organisation,
        channel=channel,
        interaction=interaction,
        customer_key="+2348000000001",
        window_started_at=now - timedelta(hours=1),
        window_expires_at=now + timedelta(hours=2),
    )

    return interaction


async def test_photo_upload_then_send_attaches_it_to_the_message(
    db, organisation, contact_centre, channel_connection, queue
):
    user, _agent_profile = await _agent(organisation, queue)
    phone = await _phone(user, register=False)
    interaction = await _simulated_thread(
        organisation, contact_centre, channel_connection
    )
    base = f"/api/v1/{organisation.id}/interactions/{interaction.id}"

    uploaded = await phone.post(
        f"{base}/attachments",
        FILES={"file": _file("card.png", PNG)},
        headers=_mobile(),
    )

    assert uploaded.status_code == 201, uploaded.content
    upload = uploaded.json()
    assert upload["kind"] == "image" and upload["mime_type"] == "image/png"

    sent = await phone.post(
        f"{base}/messages",
        json={"body": "Here is the form", "upload_id": upload["upload_id"]},
        headers={**_mobile(), "Idempotency-Key": "m06-send-photo-1"},
    )

    assert sent.status_code == 200, sent.content

    thread = (await phone.get(f"{base}/conversation", headers=_mobile())).json()
    [message] = thread["messages"]
    assert message["body"] == "Here is the form"
    [attachment] = message["attachments"]
    assert attachment["kind"] == "image" and attachment["filename"] == "card.png"
    assert await MessageAsset.objects.filter(message_id=message["id"]).aexists()

    reused = await phone.post(
        f"{base}/messages",
        json={"body": "again", "upload_id": upload["upload_id"]},
        headers=_mobile(),
    )

    assert reused.status_code == 404  # an upload is sent once


async def test_upload_rejects_other_file_types(
    db, organisation, contact_centre, channel_connection, queue
):
    user, _agent_profile = await _agent(organisation, queue)
    phone = await _phone(user, register=False)
    interaction = await _simulated_thread(
        organisation, contact_centre, channel_connection
    )

    response = await phone.post(
        f"/api/v1/{organisation.id}/interactions/{interaction.id}/attachments",
        FILES={"file": _file("card.png", b"GIF89a" + b"\x00" * 32)},
        headers=_mobile(),
    )

    assert response.status_code in {400, 422}, response.content


def _file(name: str, content: bytes):
    from django.core.files.uploadedfile import SimpleUploadedFile

    return SimpleUploadedFile(name, content, content_type="application/octet-stream")

"""S21: WhatsApp in the desk (thread, 24h window, templates) and density."""

from datetime import timedelta
from unittest.mock import patch

import pytest
from django.test import override_settings
from django.utils import timezone

from apps.interactions.models import Interaction
from apps.messaging.models import (
    ConversationSession,
    Message,
    MessageTemplate,
    MessagingChannel,
)
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient
from testkit.tokens import aissue_hs256_token

pytestmark = [pytest.mark.integration, pytest.mark.django_db(transaction=True)]

SECRET = "s21-desk-channel-test-secret-32-bytes"
AUTH = dict(
    AUTH_JWT_SECRET=SECRET, AUTH_TOKEN_SECRET=SECRET, AUTH_JWT_ALGORITHM="HS256"
)


@pytest.fixture(autouse=True)
def _auth():
    with (
        override_settings(**AUTH),
        patch(
            "apps.agents.services.desk_messaging.require_plan_entitlement",
            return_value=None,
        ),
    ):
        yield


async def _client(organisation, role="agent"):
    user = await factories.UserFactory.create()
    await factories.MembershipFactory.create(
        organisation=organisation, user=user, role=role
    )
    token = await aissue_hs256_token(
        subject=str(user.pk), organisation_id=str(organisation.id), secret=SECRET
    )

    return user, AuthenticatedTestAsyncClient(token=token)


async def _whatsapp(organisation, contact_centre, channel_connection, *, open_window):
    channel = await MessagingChannel.objects.acreate(
        organisation=organisation,
        contact_centre=contact_centre,
        channel_connection=channel_connection,
        channel_type=MessagingChannel.ChannelType.WHATSAPP,
        provider_type=MessagingChannel.ProviderType.META_CLOUD,
        name="WA",
        status=MessagingChannel.Status.ACTIVE,
    )

    interaction = await factories.InteractionFactory.create(
        organisation=organisation,
        contact_centre=contact_centre,
        channel_connection=channel_connection,
        channel=Interaction.Channel.WHATSAPP,
        status=Interaction.Status.IN_PROGRESS,
        from_number="+2348000000001",
        customer_ref="+2348000000001",
        is_simulation=True,
        metadata={"messaging_channel_id": str(channel.id)},
    )

    now = timezone.now()
    await ConversationSession.objects.acreate(
        organisation=organisation,
        channel=channel,
        interaction=interaction,
        customer_key="+2348000000001",
        window_started_at=now - timedelta(hours=1),
        window_expires_at=now + timedelta(hours=2)
        if open_window
        else now - timedelta(minutes=5),
    )

    await Message.objects.acreate(
        organisation=organisation,
        interaction=interaction,
        channel=channel,
        direction=Message.Direction.INBOUND,
        body="My card was declined",
        status=Message.Status.RECEIVED,
    )

    await MessageTemplate.objects.acreate(
        organisation=organisation, channel=channel, name="follow_up", locale="en"
    )

    return interaction


async def test_thread_window_and_templates(
    db, organisation, contact_centre, channel_connection
):
    interaction = await _whatsapp(
        organisation, contact_centre, channel_connection, open_window=True
    )
    _, client = await _client(organisation)
    response = await client.get(
        f"/api/v1/{organisation.id}/interactions/{interaction.id}/conversation"
    )
    assert response.status_code == 200, response.content
    body = response.json()
    assert body["channel"] == "whatsapp"
    assert body["window_open"] is True and body["window_expires_at"]
    assert [m["body"] for m in body["messages"]] == ["My card was declined"]
    assert [t["name"] for t in body["templates"]] == ["follow_up"]


async def test_agent_reply_inside_the_window_is_stored_and_announced(
    db, organisation, contact_centre, channel_connection
):
    interaction = await _whatsapp(
        organisation, contact_centre, channel_connection, open_window=True
    )
    _, client = await _client(organisation)
    frames = []

    async def capture(**kwargs):
        frames.append(kwargs)

    with patch("apps.agents.services.desk_messaging.publish_workspace_frame", capture):
        response = await client.post(
            f"/api/v1/{organisation.id}/interactions/{interaction.id}/messages",
            json={"body": "Let me check that for you", "idempotency_key": "k1"},
        )

    assert response.status_code == 200, response.content
    assert response.json()["status"] == "sent"
    sent = await Message.objects.aget(interaction=interaction, direction="outbound")
    assert sent.body == "Let me check that for you"
    assert frames[0]["frame"] == "interaction.updated"


async def test_free_form_is_blocked_once_the_window_closes_but_templates_send(
    db, organisation, contact_centre, channel_connection
):
    interaction = await _whatsapp(
        organisation, contact_centre, channel_connection, open_window=False
    )
    _, client = await _client(organisation)
    url = f"/api/v1/{organisation.id}/interactions/{interaction.id}/messages"

    with patch("apps.agents.services.desk_messaging.publish_workspace_frame"):
        blocked = await client.post(url, json={"body": "Hello again"})
        assert blocked.status_code == 400
        assert "24-hour" in blocked.json()["detail"]
        templated = await client.post(url, json={"template_name": "follow_up"})

    assert templated.status_code == 200, templated.content
    convo = await client.get(
        f"/api/v1/{organisation.id}/interactions/{interaction.id}/conversation"
    )
    assert convo.json()["window_open"] is False


async def test_density_preference_round_trip(db, organisation):
    _, client = await _client(organisation)
    base = f"/api/v1/{organisation.id}/me/preferences"
    first = await client.get(base)
    assert first.status_code == 200
    assert first.json() == {
        "density": None,
        "channel_defaults": {"whatsapp": "compact", "voice": "comfortable"},
    }
    saved = await client.put(base, json={"density": "compact"})
    assert saved.status_code == 200 and saved.json()["density"] == "compact"
    assert (await client.get(base)).json()["density"] == "compact"
    assert (await client.put(base, json={"density": "tiny"})).status_code == 422

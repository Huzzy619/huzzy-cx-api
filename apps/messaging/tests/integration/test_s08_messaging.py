"""S08 messaging plane: ingest, window, generic round-trip, outbound idempotency."""

import asyncio
import hashlib
import hmac
import json
from datetime import timedelta
from unittest.mock import MagicMock, patch

import httpx
import pytest
import respx
from asgiref.sync import async_to_sync, sync_to_async
from django.core.cache import cache
from django.utils import timezone

from apps.common.exceptions import PermissionDeniedError, ValidationError
from apps.common.outbox import OutboxEvent
from apps.contact_centres.models import ChannelConnection
from apps.identity.models import OrganisationMembership
from apps.integrations.services.vault import store_secret
from apps.interactions.models import Interaction, InteractionEvent
from apps.messaging.models import (
    ConversationSession,
    Message,
    MessageAsset,
    MessagingChannel,
)
from apps.messaging.registry import assert_connectable, get_adapter
from apps.messaging.services import ingest, outbound, sessions
from apps.messaging.services.agent import escalate as escalate_agent
from apps.workflows.models import WorkflowDefinition
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient

pytestmark = [pytest.mark.integration, pytest.mark.django_db]

META_PAYLOAD = {
    "object": "whatsapp_business_account",
    "entry": [
        {
            "id": "WABA",
            "changes": [
                {
                    "value": {
                        "messaging_product": "whatsapp",
                        "metadata": {"phone_number_id": "pn_msg"},
                        "messages": [
                            {
                                "from": "2348011111111",
                                "id": "wamid.TEST001",
                                "timestamp": "1710000000",
                                "type": "text",
                                "text": {"body": "Hello from WhatsApp"},
                            }
                        ],
                    },
                    "field": "messages",
                }
            ],
        }
    ],
}
GENERIC_OUT = "https://chat.example/out"


@pytest.fixture(autouse=True)
def messaging_settings(settings):
    settings.TEMPORAL_WORKFLOWS = "celery"
    # Local development: unsigned Meta webhooks are accepted without a secret.
    settings.DEBUG = True
    settings.META_APP_SECRET = ""
    cache.clear()


@pytest.fixture(autouse=True)
def paid_plan(organisation):
    """Messaging channels are a paid feature: Business includes all of them."""
    return async_to_sync(factories.BillingCustomerLinkFactory.create)(
        organisation=organisation, plan_code="kora_business_monthly"
    )


@pytest.fixture
def agent_starts(monkeypatch) -> list[dict]:
    started: list[dict] = []

    async def fake_ensure(**kwargs) -> str:
        started.append(kwargs)
        return "skipped"

    monkeypatch.setattr(
        "apps.messaging.services.ingest.ensure_digital_agent", fake_ensure
    )
    return started


async def _meta_channel(organisation, contact_centre, *, name="WA msg"):
    vault = await sync_to_async(store_secret)(
        organisation=organisation,
        payload={"access_token": "meta-token"},
    )
    connection = await ChannelConnection.objects.acreate(
        organisation=organisation,
        contact_centre=contact_centre,
        channel=ChannelConnection.Channel.WHATSAPP,
        provider="meta_cloud",
        provider_account_id="pn_msg",
        inbound_number="+2348000000001",
        credential_reference=vault,
    )
    return await MessagingChannel.objects.acreate(
        organisation=organisation,
        contact_centre=contact_centre,
        name=name,
        channel_type=MessagingChannel.ChannelType.WHATSAPP,
        provider_type=MessagingChannel.ProviderType.META_CLOUD,
        status=MessagingChannel.Status.ACTIVE,
        phone_number_id="pn_msg",
        display_address="+2348000000001",
        webhook_verify_token="verify-me",
        access_token_vault_ref=vault,
        channel_connection=connection,
    )


async def _generic_channel(organisation, contact_centre, *, outbound_url=GENERIC_OUT):
    vault = await sync_to_async(store_secret)(
        organisation=organisation,
        payload={
            "access_token": "gw-token",
            "signing_secret": "gw-secret",
        },
    )
    connection = await ChannelConnection.objects.acreate(
        organisation=organisation,
        contact_centre=contact_centre,
        channel=ChannelConnection.Channel.WEBCHAT,
        provider="generic_webhook",
        provider_account_id="gw1",
        inbound_number="gw:gw1",
        credential_reference=vault,
    )
    return await MessagingChannel.objects.acreate(
        organisation=organisation,
        contact_centre=contact_centre,
        name="Custom chat",
        channel_type=MessagingChannel.ChannelType.WEBCHAT,
        provider_type=MessagingChannel.ProviderType.GENERIC_WEBHOOK,
        status=MessagingChannel.Status.ACTIVE,
        outbound_url=outbound_url,
        webhook_verify_token="gw-verify",
        access_token_vault_ref=vault,
        signing_secret_vault_ref=vault,
        channel_connection=connection,
    )


async def _chat_interaction(organisation, contact_centre, channel, customer: str):
    return await factories.InteractionFactory.create(
        organisation=organisation,
        contact_centre=contact_centre,
        channel_connection=channel.channel_connection,
        channel=Interaction.Channel.WEBCHAT,
        customer_ref=customer,
        from_number=customer,
        metadata={"messaging_channel_id": str(channel.id)},
    )


async def _post_webhook(channel, body: bytes, headers: dict | None = None):
    return await AuthenticatedTestAsyncClient().post(
        f"/api/v1/webhooks/messaging/{channel.id}", data=body, headers=headers or {}
    )


async def test_meta_webhook_creates_interaction_and_message(
    organisation, contact_centre, agent_starts
):
    channel = await _meta_channel(organisation, contact_centre)
    response = await _post_webhook(channel, json.dumps(META_PAYLOAD).encode())

    assert response.status_code == 200, response.content
    assert response.json()["accepted"] == 1
    assert response.json()["duplicates"] == 0
    msg = await Message.objects.select_related("interaction").aget(
        provider_message_id="wamid.TEST001"
    )
    assert msg.body == "Hello from WhatsApp"
    assert msg.direction == Message.Direction.INBOUND
    interaction = msg.interaction
    assert interaction.channel == Interaction.Channel.WHATSAPP
    assert await ConversationSession.objects.filter(
        interaction=interaction, customer_key="2348011111111"
    ).aexists()
    assert await OutboxEvent.objects.filter(event_type="message.received").aexists()
    assert agent_starts[0]["interaction_id"] == interaction.id
    assert agent_starts[0]["inbound"]["message_id"] == str(msg.id)


async def test_duplicate_provider_message_id_is_deduped(
    organisation, contact_centre, agent_starts
):
    channel = await _meta_channel(organisation, contact_centre, name="WA dup")
    body = json.dumps(META_PAYLOAD).encode()
    first = await ingest.handle_webhook(channel_id=channel.id, headers={}, body=body)
    second = await ingest.handle_webhook(channel_id=channel.id, headers={}, body=body)
    assert first["accepted"] == 1
    assert second["duplicates"] == 1
    assert (
        await Message.objects.filter(provider_message_id="wamid.TEST001").acount() == 1
    )
    assert len(agent_starts) == 1


async def test_redelivery_after_cache_expiry_is_still_deduped(
    organisation, contact_centre, agent_starts
):
    channel = await _meta_channel(organisation, contact_centre, name="WA expiry")
    body = json.dumps(META_PAYLOAD).encode()
    await ingest.handle_webhook(channel_id=channel.id, headers={}, body=body)
    await cache.aclear()

    again = await ingest.handle_webhook(channel_id=channel.id, headers={}, body=body)

    assert again["duplicates"] == 1
    assert again["outcomes"][0]["interaction_id"] is not None
    assert (
        await Message.objects.filter(provider_message_id="wamid.TEST001").acount() == 1
    )
    assert len(agent_starts) == 1


async def test_meta_signature_required_when_secret_set(
    organisation, contact_centre, settings, agent_starts
):
    settings.META_APP_SECRET = "app-secret"
    channel = await _meta_channel(organisation, contact_centre, name="WA sig")
    body = json.dumps(META_PAYLOAD).encode()
    with pytest.raises(ValidationError, match="signature"):
        await ingest.handle_webhook(channel_id=channel.id, headers={}, body=body)
    digest = hmac.new(b"app-secret", body, hashlib.sha256).hexdigest()
    result = await ingest.handle_webhook(
        channel_id=channel.id,
        headers={"X-Hub-Signature-256": f"sha256={digest}"},
        body=body,
    )
    assert result["accepted"] == 1


async def test_meta_24h_window_requires_template_outside(organisation, contact_centre):
    channel = await _meta_channel(organisation, contact_centre, name="WA window")
    interaction = await factories.InteractionFactory.create(
        organisation=organisation,
        contact_centre=contact_centre,
        channel_connection=channel.channel_connection,
        channel=Interaction.Channel.WHATSAPP,
        customer_ref="2348011111111",
        from_number="2348011111111",
        metadata={"messaging_channel_id": str(channel.id)},
    )
    await ConversationSession.objects.acreate(
        organisation=organisation,
        channel=channel,
        interaction=interaction,
        customer_key="2348011111111",
        window_started_at=timezone.now() - timedelta(hours=30),
        window_expires_at=timezone.now() - timedelta(hours=1),
        last_customer_message_at=timezone.now() - timedelta(hours=30),
    )
    assert not await sessions.can_send_freeform(
        channel=channel, customer_key="2348011111111"
    )
    with pytest.raises(ValidationError, match="template"):
        await outbound.send_outbound(
            organisation_id=organisation.id,
            interaction_id=interaction.id,
            body="late reply",
            idempotency_key="late-1",
        )
    assert not await Message.objects.filter(idempotency_key="late-1").aexists()

    # Inside window after reopen
    await sync_to_async(sessions.open_or_extend_session)(
        channel=channel,
        interaction=interaction,
        customer_key="2348011111111",
        from_customer=True,
    )
    assert await sessions.can_send_freeform(
        channel=channel, customer_key="2348011111111"
    )


@respx.mock
async def test_generic_webhook_round_trip(organisation, contact_centre, agent_starts):
    channel = await _generic_channel(organisation, contact_centre)
    inbound = {
        "id": "gw-msg-1",
        "from": "user-42",
        "text": "status please",
        "timestamp": 1710000000,
    }
    body = json.dumps(inbound).encode()
    sig = hmac.new(b"gw-secret", body, hashlib.sha256).hexdigest()
    response = await _post_webhook(channel, body, {"X-Signature": sig})
    assert response.status_code == 200, response.content
    assert response.json()["accepted"] == 1
    interaction_id = response.json()["outcomes"][0]["interaction_id"]

    route = respx.post(GENERIC_OUT).mock(
        return_value=httpx.Response(200, json={"id": "out-1"})
    )
    sent = await outbound.send_outbound(
        organisation_id=organisation.id,
        interaction_id=interaction_id,
        body="Here is your status",
        idempotency_key="out-idem-1",
    )
    assert sent["status"] == Message.Status.SENT
    assert sent["provider_message_id"] == "out-1"
    assert route.calls.last.request.headers["Authorization"] == "Bearer gw-token"


async def test_generic_webhook_rejects_bad_signature(organisation, contact_centre):
    channel = await _generic_channel(organisation, contact_centre)
    body = json.dumps({"id": "gw-bad", "from": "u", "text": "x"}).encode()
    response = await _post_webhook(channel, body, {"X-Signature": "nope"})
    assert response.status_code == 400
    assert not await Message.objects.filter(provider_message_id="gw-bad").aexists()


@respx.mock
async def test_outbound_idempotency_no_double_send(organisation, contact_centre):
    channel = await _generic_channel(
        organisation, contact_centre, outbound_url="https://chat.example/idem"
    )
    interaction = await _chat_interaction(
        organisation, contact_centre, channel, "user-99"
    )
    route = respx.post("https://chat.example/idem").mock(
        return_value=httpx.Response(200, json={"id": "once"})
    )
    first = await outbound.send_outbound(
        organisation_id=organisation.id,
        interaction_id=interaction.id,
        body="hi",
        idempotency_key="stable-key",
    )
    second = await outbound.send_outbound(
        organisation_id=organisation.id,
        interaction_id=interaction.id,
        body="hi again",
        idempotency_key="stable-key",
    )
    assert first["duplicate"] is False
    assert second["duplicate"] is True
    assert first["message_id"] == second["message_id"]
    assert route.call_count == 1


@respx.mock
async def test_failed_provider_send_leaves_message_queued(organisation, contact_centre):
    channel = await _generic_channel(
        organisation, contact_centre, outbound_url="https://chat.example/down"
    )
    interaction = await _chat_interaction(
        organisation, contact_centre, channel, "user-7"
    )
    respx.post("https://chat.example/down").mock(return_value=httpx.Response(503))

    with pytest.raises(httpx.HTTPStatusError):
        await outbound.send_outbound(
            organisation_id=organisation.id,
            interaction_id=interaction.id,
            body="hi",
            idempotency_key="down-1",
        )
    message = await Message.objects.aget(idempotency_key="down-1")
    assert message.status == Message.Status.QUEUED


@pytest.mark.parametrize("provider", ["instagram", "discord", "tiktok"])
async def test_there_are_no_placeholder_connectors(provider):
    with pytest.raises(ValidationError, match="Unknown messaging provider"):
        assert_connectable(provider)
    with pytest.raises(ValidationError, match="Unknown messaging provider"):
        get_adapter(provider)


async def test_connect_meta_list_and_disable(organisation, contact_centre):
    user = await factories.UserFactory.create()
    membership = await factories.MembershipFactory.create(
        organisation=organisation, user=user, role=OrganisationMembership.Role.OWNER
    )
    client = AuthenticatedTestAsyncClient()

    async def call(method: str, path: str, **params):
        return await client.request(
            method,
            f"/api/v1/{organisation.id}/messaging{path}",
            user_id=user.pk,
            organisation_id=organisation.id,
            role=OrganisationMembership.Role.OWNER,
            membership_id=membership.pk,
            **params,
        )

    created = await call(
        "POST",
        "/channels/connect/meta",
        json={
            "contact_centre_id": str(contact_centre.id),
            "name": "Connect WA",
            "phone_number_id": "pn_connect",
            "access_token": "tok",
            "display_address": "+234800",
        },
    )
    assert created.status_code == 201, created.content
    row = created.json()
    assert row["webhook_url"].endswith(f"/api/v1/webhooks/messaging/{row['id']}")
    assert row["webhook_verify_token"]

    duplicate = await call(
        "POST",
        "/channels/connect/meta",
        json={
            "contact_centre_id": str(contact_centre.id),
            "name": "Connect WA",
            "phone_number_id": "pn_other",
            "access_token": "tok",
        },
    )
    assert duplicate.status_code == 400, duplicate.content
    assert not await ChannelConnection.objects.filter(
        provider_account_id="pn_other"
    ).aexists()

    listed = await call("GET", "/channels")
    assert listed.status_code == 200, listed.content
    assert [c["id"] for c in listed.json()["items"]] == [row["id"]]

    template = await call(
        "POST",
        f"/channels/{row['id']}/templates",
        json={"name": "welcome", "locale": "en", "components": []},
    )
    assert template.status_code == 201, template.content
    templates = await call("GET", f"/channels/{row['id']}/templates")
    assert [t["name"] for t in templates.json()] == ["welcome"]

    disabled = await call("POST", f"/channels/{row['id']}/disable")
    assert disabled.status_code == 200, disabled.content
    assert disabled.json()["status"] == MessagingChannel.Status.DISABLED
    connection = await ChannelConnection.objects.aget(provider_account_id="pn_connect")
    assert connection.status == ChannelConnection.Status.DISABLED
    assert (await call("GET", "/channels")).json()["items"] == []


async def test_escalate_digital_agent(organisation, contact_centre):
    channel = await _meta_channel(organisation, contact_centre, name="WA esc")
    queue = await factories.QueueFactory.create(
        organisation=organisation, contact_centre=contact_centre
    )
    interaction = await factories.InteractionFactory.create(
        organisation=organisation,
        contact_centre=contact_centre,
        channel_connection=channel.channel_connection,
        channel=Interaction.Channel.WHATSAPP,
        customer_ref="2348011111111",
        metadata={"messaging_channel_id": str(channel.id)},
        status=Interaction.Status.ACTIVE,
    )
    fake = MagicMock(
        status="reserved",
        queue_id=queue.id,
        assignment_id=None,
        reserved_agent_id=None,
        overflow_action="",
        fallback_message="",
    )
    with patch(
        "apps.messaging.services.agent.escalate_interaction",
        return_value=fake,
    ) as mocked:
        outcome = await escalate_agent(
            organisation_id=organisation.id,
            interaction_id=interaction.id,
            queue_id=queue.id,
            reason="test",
        )
    assert outcome["status"] == "reserved"
    assert mocked.called
    assert mocked.call_args.kwargs["reason"] == "test"


@respx.mock
async def test_worker_reply_and_trace(organisation, contact_centre, settings):
    settings.TEMPORAL_WORKER_TOKEN = "worker"
    channel = await _generic_channel(organisation, contact_centre)
    interaction = await _chat_interaction(
        organisation, contact_centre, channel, "user-5"
    )
    respx.post(GENERIC_OUT).mock(return_value=httpx.Response(200, json={"id": "r1"}))
    client = AuthenticatedTestAsyncClient(token="worker")
    base = f"/api/v1/{organisation.id}/internal/messaging"

    replied = await client.post(
        f"{base}/reply",
        json={
            "organisation_id": str(organisation.id),
            "interaction_id": str(interaction.id),
            "body": "On it",
            "idempotency_key": "reply-1",
        },
    )
    assert replied.status_code == 200, replied.content
    assert replied.json()["provider_message_id"] == "r1"

    for turn in ("t1", "t2"):
        traced = await client.post(
            f"{base}/trace",
            json={
                "organisation_id": str(organisation.id),
                "interaction_id": str(interaction.id),
                "trace": {"turn_id": turn},
            },
        )
        assert traced.status_code == 200, traced.content
    assert traced.json()["trace_count"] == 2
    assert (
        await InteractionEvent.objects.filter(
            interaction=interaction, event_type="digital.decision_trace"
        ).acount()
        == 2
    )


async def test_inbound_media_is_stored(organisation, contact_centre, agent_starts):
    channel = await _meta_channel(organisation, contact_centre, name="WA media")
    payload = json.loads(json.dumps(META_PAYLOAD))
    message = payload["entry"][0]["changes"][0]["value"]["messages"][0]
    message.update(
        {"type": "image", "image": {"id": "media-1", "mime_type": "image/png"}}
    )

    with respx.mock:
        respx.get("https://graph.facebook.com/v21.0/media-1").mock(
            return_value=httpx.Response(
                200, json={"url": "https://cdn.example/m1", "mime_type": "image/png"}
            )
        )
        respx.get("https://cdn.example/m1").mock(
            return_value=httpx.Response(200, content=b"PNG")
        )
        result = await ingest.handle_webhook(
            channel_id=channel.id, headers={}, body=json.dumps(payload).encode()
        )

    assert result["accepted"] == 1
    asset = await MessageAsset.objects.aget(provider_media_id="media-1")
    assert asset.size_bytes == 3
    assert asset.mime_type == "image/png"


async def test_messaging_webhook_http_and_voice_path_unaffected(
    organisation, contact_centre, agent_starts
):
    channel = await _meta_channel(organisation, contact_centre, name="WA http")
    client = AuthenticatedTestAsyncClient()
    verify = await client.get(
        f"/api/v1/webhooks/messaging/{channel.id}"
        "?hub.mode=subscribe&hub.verify_token=verify-me&hub.challenge=challenge-123"
    )
    assert verify.status_code == 200
    assert verify.content == b"challenge-123"

    post = await _post_webhook(channel, json.dumps(META_PAYLOAD).encode())
    assert post.status_code == 200

    # Voice WhatsApp route still mounts (404 for unknown connection, not 404 route)
    voice = await client.get(
        "/api/v1/webhooks/whatsapp/00000000-0000-0000-0000-000000000001"
        "?hub.mode=subscribe&hub.verify_token=x&hub.challenge=y"
    )
    assert voice.status_code in {404, 400, 403}


async def test_cache_claim_release_on_failure(
    organisation, contact_centre, monkeypatch
):
    channel = await _meta_channel(organisation, contact_centre, name="WA claim")

    async def boom(**kwargs):
        raise RuntimeError("fail after claim")

    monkeypatch.setattr("apps.messaging.services.ingest._ingest_one", boom)
    body = json.dumps(META_PAYLOAD).encode()
    with pytest.raises(RuntimeError):
        await ingest.handle_webhook(channel_id=channel.id, headers={}, body=body)
    # Key released so retry can claim again
    key = f"messaging:webhook:{channel.id}:wamid.TEST001"
    assert await cache.aget(key) is None


@pytest.mark.parametrize(
    ("plan_code", "make_channel"),
    [
        ("kora_default", _meta_channel),
        ("kora_default", _generic_channel),
        # Starter includes WhatsApp but not the other channels.
        ("kora_starter_monthly", _generic_channel),
    ],
)
async def test_plan_without_the_channel_refuses_inbound_messages(
    organisation, contact_centre, paid_plan, agent_starts, plan_code, make_channel
):
    paid_plan.plan_code = plan_code
    await paid_plan.asave(update_fields=["plan_code"])
    channel = await make_channel(organisation, contact_centre)

    with pytest.raises(PermissionDeniedError):
        await ingest.handle_webhook(
            channel_id=channel.id,
            headers={},
            body=json.dumps(META_PAYLOAD).encode(),
        )

    assert not await Message.objects.filter(organisation=organisation).aexists()


async def test_inbound_message_on_a_channel_bound_to_a_workflow(
    organisation, contact_centre, agent_starts
):
    channel = await _meta_channel(organisation, contact_centre, name="WA flow")
    # Unpublished, so the simple agent still answers.
    channel.workflow_definition = await WorkflowDefinition.objects.acreate(
        organisation=organisation, name="Chat", draft_json={}
    )
    await channel.asave(update_fields=["workflow_definition"])

    result = await ingest.handle_webhook(
        channel_id=channel.id, headers={}, body=json.dumps(META_PAYLOAD).encode()
    )

    assert result["accepted"] == 1
    assert len(agent_starts) == 1


# Phone guard: WhatsApp replies outside production only reach allowlisted numbers.

META_SEND = "https://graph.facebook.com/v21.0/pn_msg/messages"
WA_CUSTOMER = "2348011111111"


async def _open_whatsapp_window(organisation, contact_centre):
    channel = await _meta_channel(organisation, contact_centre, name="WA guard")
    interaction = await _chat_interaction(
        organisation, contact_centre, channel, WA_CUSTOMER
    )
    await sync_to_async(sessions.open_or_extend_session)(
        channel=channel,
        interaction=interaction,
        customer_key=WA_CUSTOMER,
        from_customer=True,
    )
    return interaction


@respx.mock
async def test_sandboxed_whatsapp_reply_never_reaches_meta(
    organisation, contact_centre, settings
):
    settings.PHONE_SANDBOX = True
    settings.PHONE_SANDBOX_ALLOWLIST = []
    interaction = await _open_whatsapp_window(organisation, contact_centre)
    route = respx.post(META_SEND).mock(
        return_value=httpx.Response(200, json={"messages": [{"id": "wamid.X"}]})
    )
    sent = await outbound.send_outbound(
        organisation_id=organisation.id,
        interaction_id=interaction.id,
        body="Checking now",
        idempotency_key="guard-1",
    )
    assert not route.called
    assert sent["status"] == Message.Status.FAILED
    message = await Message.objects.aget(idempotency_key="guard-1")
    assert message.raw == {"suppressed": "sandbox", "provider_called": False}


@respx.mock
async def test_allowlisted_whatsapp_reply_is_sent(
    organisation, contact_centre, settings
):
    settings.PHONE_SANDBOX = True
    settings.PHONE_SANDBOX_ALLOWLIST = [f"+{WA_CUSTOMER}"]
    interaction = await _open_whatsapp_window(organisation, contact_centre)
    route = respx.post(META_SEND).mock(
        return_value=httpx.Response(200, json={"messages": [{"id": "wamid.Y"}]})
    )
    sent = await outbound.send_outbound(
        organisation_id=organisation.id,
        interaction_id=interaction.id,
        body="Checking now",
        idempotency_key="guard-2",
    )
    assert route.called
    assert sent["status"] == Message.Status.SENT


@respx.mock
async def test_sandbox_does_not_touch_non_phone_channels(
    organisation, contact_centre, settings
):
    settings.PHONE_SANDBOX = True
    settings.PHONE_SANDBOX_ALLOWLIST = []
    channel = await _generic_channel(
        organisation, contact_centre, outbound_url="https://chat.example/guard"
    )
    interaction = await _chat_interaction(
        organisation, contact_centre, channel, "user-7"
    )
    route = respx.post("https://chat.example/guard").mock(
        return_value=httpx.Response(200, json={"id": "chat-1"})
    )
    sent = await outbound.send_outbound(
        organisation_id=organisation.id,
        interaction_id=interaction.id,
        body="hi",
        idempotency_key="guard-3",
    )
    assert route.called
    assert sent["status"] == Message.Status.SENT


# Webhook signatures fail closed: an unreadable or missing secret refuses.


async def test_meta_webhook_is_refused_without_app_secret_outside_development(
    organisation, contact_centre, settings, agent_starts
):
    settings.DEBUG = False
    channel = await _meta_channel(organisation, contact_centre)

    with pytest.raises(ValidationError, match="signature"):
        await ingest.handle_webhook(
            channel_id=channel.id, headers={}, body=json.dumps(META_PAYLOAD).encode()
        )

    assert not await Message.objects.filter(organisation=organisation).aexists()


@pytest.mark.parametrize("payload", [None, {"access_token": "gw-token"}])
async def test_webhook_is_refused_when_the_signing_secret_cannot_be_read(
    organisation, contact_centre, agent_starts, payload
):
    channel = await _generic_channel(organisation, contact_centre)
    # Either the vault entry is gone, or it no longer holds the secret.
    channel.signing_secret_vault_ref = (
        await sync_to_async(store_secret)(organisation=organisation, payload=payload)
        if payload
        else "vault://gone"
    )
    await channel.asave(update_fields=["signing_secret_vault_ref"])

    with pytest.raises(ValidationError, match="signature"):
        await ingest.handle_webhook(
            channel_id=channel.id, headers={}, body=b'{"from": "u1", "text": "hi"}'
        )

    assert not await Message.objects.filter(organisation=organisation).aexists()


async def test_channel_connected_without_a_signing_secret_still_accepts(
    organisation, contact_centre, agent_starts
):
    channel = await _generic_channel(organisation, contact_centre)
    channel.signing_secret_vault_ref = ""
    channel.access_token_vault_ref = await sync_to_async(store_secret)(
        organisation=organisation, payload={"access_token": "gw-token"}
    )
    await channel.asave(
        update_fields=["signing_secret_vault_ref", "access_token_vault_ref"]
    )

    result = await ingest.handle_webhook(
        channel_id=channel.id, headers={}, body=b'{"from": "u1", "text": "hi"}'
    )

    assert result["accepted"] == 1


async def test_released_claim_is_deleted_once(
    organisation, contact_centre, monkeypatch
):
    channel = await _meta_channel(organisation, contact_centre)
    deleted: list[str] = []
    delete = cache.adelete

    async def spy(key, *args, **kwargs):
        deleted.append(key)
        return await delete(key, *args, **kwargs)

    async def boom(**kwargs):
        raise RuntimeError("fail after claim")

    monkeypatch.setattr(cache, "adelete", spy)
    monkeypatch.setattr("apps.messaging.services.ingest._ingest_one", boom)
    with pytest.raises(RuntimeError):
        await ingest.handle_webhook(
            channel_id=channel.id, headers={}, body=json.dumps(META_PAYLOAD).encode()
        )

    claim = f"messaging:webhook:{channel.id}:wamid.TEST001"
    assert [key for key in deleted if key == claim] == [claim]


# A retry with the same key re-sends only when the provider did not take the message.


async def _reply(organisation, interaction, key: str, **kwargs):
    return await outbound.send_outbound(
        organisation_id=organisation.id,
        interaction_id=interaction.id,
        body="Checking now",
        idempotency_key=key,
        **kwargs,
    )


SENT_REPLY = httpx.Response(200, json={"messages": [{"id": "wamid.RETRY"}]})


@pytest.mark.parametrize(
    "failure",
    [
        httpx.ConnectError("refused"),
        httpx.ConnectTimeout("no connection"),
        httpx.Response(400, json={"error": "bad request"}),
        httpx.Response(429),
    ],
)
@respx.mock
async def test_retry_sends_a_message_the_provider_did_not_take(
    organisation, contact_centre, failure
):
    interaction = await _open_whatsapp_window(organisation, contact_centre)
    route = respx.post(META_SEND).mock(side_effect=[failure, SENT_REPLY])

    with pytest.raises(httpx.HTTPError):
        await _reply(organisation, interaction, "retry-1")
    failed = await Message.objects.aget(idempotency_key="retry-1")
    assert failed.status == Message.Status.FAILED

    sent = await _reply(organisation, interaction, "retry-1")

    assert route.call_count == 2
    assert sent["status"] == Message.Status.SENT
    assert sent["duplicate"] is False
    assert sent["message_id"] == str(failed.id)
    assert (await _reply(organisation, interaction, "retry-1"))["duplicate"] is True
    assert route.call_count == 2


@pytest.mark.parametrize(
    "failure",
    [
        httpx.ReadTimeout("no answer"),
        httpx.RemoteProtocolError("dropped"),
        httpx.Response(500),
        httpx.Response(409),
        httpx.Response(200, content=b"not json"),
    ],
)
@respx.mock
async def test_retry_never_resends_a_message_the_provider_may_have_taken(
    organisation, contact_centre, failure
):
    interaction = await _open_whatsapp_window(organisation, contact_centre)
    route = respx.post(META_SEND).mock(side_effect=[failure, SENT_REPLY])

    with pytest.raises((httpx.HTTPError, ValueError)):
        await _reply(organisation, interaction, "unsure-1")
    again = await _reply(organisation, interaction, "unsure-1")

    assert route.call_count == 1
    assert again["duplicate"] is True
    assert again["status"] == Message.Status.QUEUED


@respx.mock
async def test_retry_sends_when_preparing_the_attachment_failed(
    organisation, contact_centre, monkeypatch
):
    interaction = await _open_whatsapp_window(organisation, contact_centre)
    route = respx.post(META_SEND).mock(return_value=SENT_REPLY)
    attempts: list[int] = []

    async def flaky_media(*args, **kwargs) -> None:
        attempts.append(1)
        if len(attempts) == 1:
            raise RuntimeError("storage down")

    monkeypatch.setattr(outbound, "_add_media", flaky_media)

    with pytest.raises(RuntimeError):
        await _reply(organisation, interaction, "media-retry", upload=object())
    sent = await _reply(organisation, interaction, "media-retry", upload=object())

    assert sent["status"] == Message.Status.SENT
    assert route.call_count == 1


@respx.mock
async def test_concurrent_retries_send_once(organisation, contact_centre):
    interaction = await _open_whatsapp_window(organisation, contact_centre)
    route = respx.post(META_SEND).mock(
        side_effect=[httpx.ConnectError("refused"), SENT_REPLY, SENT_REPLY]
    )
    with pytest.raises(httpx.ConnectError):
        await _reply(organisation, interaction, "race-1")

    results = await asyncio.gather(
        _reply(organisation, interaction, "race-1"),
        _reply(organisation, interaction, "race-1"),
    )

    assert route.call_count == 2
    assert sorted(result["duplicate"] for result in results) == [False, True]

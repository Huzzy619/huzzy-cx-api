"""Inbound messaging webhook ingest."""

import json
import logging
import uuid
from dataclasses import dataclass
from uuid import UUID

from django.conf import settings
from django.db import IntegrityError, connection, transaction
from django.utils import timezone

from apps.billing.services.plans.entitlements import require_plan_entitlement
from apps.common.cache import cache
from apps.common.db import atomic_core
from apps.common.exceptions import NotFoundError, ValidationError
from apps.common.outbox import write_outbox_event
from apps.common.phone import normalise_phone
from apps.integrations.services.security.vault import aload_secret
from apps.interactions.models import Interaction, InteractionEvent
from apps.interactions.services.lifecycle.events import (
    DomainEventInput,
    apply_interaction_event,
)
from apps.interactions.state import TERMINAL_STATES
from apps.messaging.adapters.meta_cloud import MetaCloudMessagingAdapter
from apps.messaging.models import Message, MessagingChannel
from apps.messaging.ports import CanonicalInboundMessage
from apps.messaging.registry import get_adapter
from apps.messaging.services.attachments import media as media_svc
from apps.messaging.services.conversation import sessions as session_svc
from apps.messaging.services.conversation.delivery import deliver_message

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class _Recorded:
    interaction: Interaction | None
    message: Message | None
    duplicate: bool


async def verify_webhook(
    *,
    channel_id: UUID,
    mode: str,
    token: str,
    challenge: str,
) -> str:
    channel = await _active_channel(channel_id)
    await _require_channel_entitlement(channel)
    adapter = get_adapter(channel.provider_type)
    result = adapter.verify_handshake(
        mode=mode,
        token=token,
        challenge=challenge,
        expected_token=channel.webhook_verify_token,
    )
    if result is None:
        raise ValidationError("Webhook verification failed.")

    return result


async def handle_webhook(
    *,
    channel_id: UUID,
    headers: dict,
    body: bytes,
) -> dict:
    """Check and store the messages in one provider webhook.

    The signature is checked on the raw bytes before anything is read. Each message
    is claimed by its provider id, because providers send the same webhook again.
    If storing one fails its claim is released, so the next delivery can try again.
    """

    channel = await _active_channel(channel_id)
    await _require_channel_entitlement(channel)
    adapter = get_adapter(channel.provider_type)
    secret = await _signing_secret(channel)

    sig = (
        headers.get("X-Hub-Signature-256")
        or headers.get("x-hub-signature-256")
        or headers.get("X-Signature")
        or headers.get("x-signature")
        or ""
    )
    if not adapter.verify_signature(
        body=body, signature_header=sig or None, secret=secret
    ):
        raise ValidationError("Invalid webhook signature.")

    try:
        payload = json.loads(body.decode("utf-8") or "{}")
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValidationError("Invalid JSON body.") from exc

    if not isinstance(payload, dict):
        raise ValidationError("Invalid JSON body.")

    messages = adapter.parse_inbound(
        payload=payload, path_map=channel.inbound_path_map or None
    )
    accepted = 0
    duplicates = 0
    outcomes: list[dict] = []
    for msg in messages:
        if not await _claim(channel.id, msg.provider_message_id):
            duplicates += 1

            outcomes.append(
                {
                    "provider_message_id": msg.provider_message_id,
                    "duplicate": True,
                }
            )

            continue

        try:
            outcome = await _ingest_one(channel=channel, msg=msg)
        except Exception:
            await _release(channel.id, msg.provider_message_id)
            raise

        outcomes.append(outcome)

        if outcome.get("duplicate"):
            duplicates += 1
        else:
            accepted += 1

    return {
        "accepted": accepted,
        "duplicates": duplicates,
        "outcomes": outcomes,
    }


async def _ingest_one(
    *, channel: MessagingChannel, msg: CanonicalInboundMessage
) -> dict:
    """Store one message with its files, then pass it on.

    Passing it on may fail without an error here, because the message is saved and
    the outbox tries again.
    """

    if not msg.customer_key:
        raise ValidationError("Inbound message missing customer key.")

    recorded = await _record_inbound(channel=channel, msg=msg)
    interaction, message = recorded.interaction, recorded.message
    if interaction is None or message is None:
        raise ValidationError("Inbound record missing interaction or message.")

    if recorded.duplicate:
        return {
            "provider_message_id": msg.provider_message_id,
            "duplicate": True,
            "interaction_id": str(interaction.id) if interaction else None,
            "message_id": str(message.id) if message else None,
        }

    await _store_media(channel=channel, message=message, msg=msg)

    try:
        await deliver_message(channel=channel, interaction=interaction, message=message)
    except Exception:
        # The outbox delivers it again from the message.received event.
        logger.exception("message not delivered; the outbox will retry")

    return {
        "provider_message_id": msg.provider_message_id,
        "duplicate": False,
        "interaction_id": str(interaction.id),
        "message_id": str(message.id),
    }


@atomic_core
def _record_inbound(
    *, channel: MessagingChannel, msg: CanonicalInboundMessage
) -> _Recorded:
    interaction = _get_or_create_interaction(channel=channel, msg=msg)
    session_svc.open_or_extend_session(
        channel=channel,
        interaction=interaction,
        customer_key=msg.customer_key,
        from_customer=True,
    )

    try:
        # A savepoint: without one, a uniqueness violation aborts the whole
        # transaction and the lookup below cannot run.
        with transaction.atomic():
            message = Message.objects.create(
                organisation=channel.organisation,
                interaction=interaction,
                channel=channel,
                direction=Message.Direction.INBOUND,
                provider_message_id=msg.provider_message_id,
                body=msg.body,
                status=Message.Status.RECEIVED,
                raw={
                    **(msg.raw or {}),
                    **({"media_pending": True} if msg.media else {}),
                },
            )
    except IntegrityError:
        existing = (
            Message.objects.select_related("interaction")
            .filter(
                organisation=channel.organisation,
                provider_message_id=msg.provider_message_id,
            )
            .first()
        )
        return _Recorded(
            interaction=existing.interaction if existing else None,
            message=existing,
            duplicate=True,
        )

    apply_interaction_event.sync(
        interaction_id=interaction.id,
        event=DomainEventInput(
            source=InteractionEvent.Source.PROVIDER,
            source_scope=str(channel.id),
            source_event_id=f"msg:{msg.provider_message_id}",
            event_type="message.received",
            payload={
                "message_id": str(message.id),
                "body": msg.body[:500],
                "customer_key": msg.customer_key,
                "channel_type": channel.channel_type,
            },
        ),
    )

    write_outbox_event(
        organisation=channel.organisation,
        aggregate_type="interaction",
        aggregate_id=interaction.id,
        event_type="message.received",
        payload={
            "message_id": str(message.id),
            "interaction_id": str(interaction.id),
            "channel_id": str(channel.id),
            "customer_key": msg.customer_key,
            "body": msg.body[:2000],
        },
        correlation_id=interaction.correlation_id,
    )

    return _Recorded(interaction=interaction, message=message, duplicate=False)


# A person is finishing up: what the customer writes now is a new conversation.
_FINISHED = [
    *TERMINAL_STATES,
    Interaction.Status.WRAP_UP,
    Interaction.Status.ENDED,
    Interaction.Status.PROCESSING,
]


def _get_or_create_interaction(
    *, channel: MessagingChannel, msg: CanonicalInboundMessage
) -> Interaction:
    """The customer's open conversation on this channel, or a new one.

    The lock stops two first messages from opening two conversations. Locking
    the open one stops it closing before this message is saved.
    """

    _lock_customer(channel, msg.customer_key)

    going = (
        Interaction.objects.select_for_update(of=("self",))
        .filter(
            organisation=channel.organisation,
            channel_connection=channel.channel_connection,
            customer_ref=msg.customer_key[:255],
            metadata__messaging_channel_id=str(channel.id),
        )
        .exclude(status__in=_FINISHED)
        .order_by("-created_at")
        .first()
    )
    if going is not None:
        return going

    now = timezone.now()
    return Interaction.objects.create(
        organisation=channel.organisation,
        contact_centre=channel.contact_centre,
        channel_connection=channel.channel_connection,
        channel=channel.channel_type,
        direction=Interaction.Direction.INBOUND,
        # Unique per conversation: a customer has many over time.
        provider_call_id=f"msg:{channel.id}:{uuid.uuid4().hex}",
        customer_ref=msg.customer_key[:255],
        from_number=_phone(channel, msg.customer_key)[:32],
        to_number=(channel.display_address or channel.phone_number_id)[:32],
        status=Interaction.Status.ACTIVE,
        started_at=now,
        answered_at=now,
        metadata={"messaging_channel_id": str(channel.id)},
    )


def _lock_customer(channel: MessagingChannel, customer_key: str) -> None:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
            [f"messaging:{channel.pk}:{customer_key}"],
        )


def _phone(channel: MessagingChannel, customer_key: str) -> str:
    """WhatsApp leaves out the "+", which customer records are matched with."""

    if channel.channel_type != MessagingChannel.ChannelType.WHATSAPP:
        return customer_key
    return normalise_phone(f"+{customer_key.lstrip('+')}") or customer_key


async def _store_media(
    *,
    channel: MessagingChannel,
    message: Message,
    msg: CanonicalInboundMessage,
) -> None:
    """Save what the customer attached. A file that can't be fetched is still
    recorded, so the agent knows to ask about it."""

    if not msg.media:
        return
    try:
        token = await _media_token(channel)
        for item in msg.media:
            content, mime = await _fetch_media(channel, item, token)
            await media_svc.store_message_bytes(
                organisation_id=channel.organisation_id,
                message=message,
                content=content,
                mime_type=mime,
                provider_media_id=str(item.get("id") or ""),
            )
    except Exception:
        logger.exception("media not stored message=%s", message.pk)
    finally:
        message.raw = {k: v for k, v in message.raw.items() if k != "media_pending"}
        await message.asave(update_fields=["raw", "updated_at"])


async def _media_token(channel: MessagingChannel) -> str:
    if not channel.access_token_vault_ref:
        return ""

    try:
        secrets = await aload_secret(
            organisation_id=channel.organisation_id, ref=channel.access_token_vault_ref
        )
    except Exception:
        logger.exception("vault load failed for media fetch")
        return ""

    return str(secrets.get("access_token") or "")


async def _fetch_media(
    channel: MessagingChannel, item: dict, token: str
) -> tuple[bytes, str]:
    """Download a file the customer sent, or return nothing if that fails.

    The message is still worth keeping without its file, so errors are only logged.
    """

    mime = str(item.get("mime_type") or "application/octet-stream")
    media_id, url = str(item.get("id") or ""), str(item.get("url") or "")
    adapter = get_adapter(channel.provider_type)

    try:
        if isinstance(adapter, MetaCloudMessagingAdapter):
            if media_id and token:
                return await adapter.fetch_media(media_id=media_id, access_token=token)
        elif url:
            content, served = await media_svc.fetch_url(url)
            return content, str(item.get("mime_type") or served)
    except Exception:
        logger.exception("media fetch failed channel=%s", channel.pk)

    return b"", mime


async def _signing_secret(channel: MessagingChannel) -> str:
    """The secret inbound webhooks are signed with; empty when none is configured.

    A secret that should be there but cannot be read refuses the webhook, so it
    is never mistaken for an unsigned channel.
    """

    if channel.provider_type == MessagingChannel.ProviderType.META_CLOUD:
        return (getattr(settings, "META_APP_SECRET", "") or "").strip()

    ref = channel.signing_secret_vault_ref or channel.access_token_vault_ref
    if not ref:
        return ""

    try:
        secrets = await aload_secret(organisation_id=channel.organisation_id, ref=ref)
    except NotFoundError as exc:
        logger.error("webhook signing secret unreadable for channel %s", channel.id)
        raise ValidationError("Invalid webhook signature.") from exc

    secret = str(secrets.get("signing_secret") or "")
    if channel.signing_secret_vault_ref and not secret:
        logger.error("webhook signing secret missing for channel %s", channel.id)
        raise ValidationError("Invalid webhook signature.")

    return secret


async def _active_channel(channel_id: UUID) -> MessagingChannel:
    channel = await (
        MessagingChannel.objects.select_related(
            "organisation", "contact_centre", "channel_connection"
        )
        .filter(pk=channel_id)
        .afirst()
    )
    if channel is None or channel.status != MessagingChannel.Status.ACTIVE:
        raise NotFoundError("Messaging channel not found.")

    return channel


async def _require_channel_entitlement(channel: MessagingChannel) -> None:
    await require_plan_entitlement(
        organisation_id=channel.organisation_id,
        entitlement=(
            "whatsapp_messaging"
            if channel.channel_type == MessagingChannel.ChannelType.WHATSAPP
            else "all_channels"
        ),
    )


def _claim_key(channel_id, provider_message_id: str) -> str:
    return f"messaging:webhook:{channel_id}:{provider_message_id}"


async def _claim(channel_id, provider_message_id: str) -> bool:
    if not provider_message_id:
        return True

    ttl = int(getattr(settings, "TELEPHONY_WEBHOOK_IDEMPOTENCY_TTL_SECONDS", 86400))
    return await cache.aadd(
        _claim_key(channel_id, provider_message_id), "1", timeout=ttl
    )


async def _release(channel_id, provider_message_id: str) -> None:
    if provider_message_id:
        await cache.adelete(_claim_key(channel_id, provider_message_id))

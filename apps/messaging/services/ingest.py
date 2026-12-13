"""Inbound messaging webhook ingest."""

import json
import logging
from dataclasses import dataclass
from uuid import UUID

from asgiref.sync import sync_to_async
from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.billing.services.entitlements import require_plan_entitlement
from apps.common.cache import cache
from apps.common.db import atomic_core
from apps.common.exceptions import NotFoundError, ValidationError
from apps.common.outbox import write_outbox_event
from apps.integrations.services.vault import aload_secret
from apps.interactions.models import Interaction, InteractionEvent
from apps.interactions.services.events import DomainEventInput, apply_interaction_event
from apps.messaging.adapters.meta_cloud import MetaCloudMessagingAdapter
from apps.messaging.models import Message, MessagingChannel
from apps.messaging.ports import CanonicalInboundMessage
from apps.messaging.registry import get_adapter
from apps.messaging.services import media as media_svc
from apps.messaging.services import sessions as session_svc
from apps.messaging.services.starter import ensure_digital_agent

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
    from apps.workflows.services.ingress_bind import maybe_start_bound_run
    from apps.workflows.services.mode import resolve_workflow_bind

    binding = await sync_to_async(resolve_workflow_bind)(
        organisation_id=channel.organisation_id,
        workflow_definition_id=channel.workflow_definition_id,
        has_simple_agent=True,
    )
    if binding.mode == "orchestrated":
        try:
            await maybe_start_bound_run(
                organisation_id=channel.organisation_id,
                workflow_definition_id=channel.workflow_definition_id,
                has_simple_agent=True,
                interaction_id=interaction.id,
                trigger_event="inbound.message",
                extra_state={
                    "channel": "digital",
                    "message_id": str(message.id),
                    "body": msg.body,
                    "customer_key": msg.customer_key,
                },
            )
        except Exception:
            logger.exception("workflow run start failed for messaging inbound")
    else:
        try:
            await ensure_digital_agent(
                interaction_id=interaction.id,
                organisation_id=channel.organisation_id,
                correlation_id=str(interaction.correlation_id),
                inbound={
                    "message_id": str(message.id),
                    "body": msg.body,
                    "customer_key": msg.customer_key,
                },
            )
        except Exception:
            # Outbox consumer retries ensure_digital_agent on message.received.
            logger.exception("digital agent start failed; outbox will retry")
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
                raw=msg.raw or {},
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


def _get_or_create_interaction(
    *, channel: MessagingChannel, msg: CanonicalInboundMessage
) -> Interaction:
    # Prefer open session interaction within window.
    from apps.messaging.models import ConversationSession

    open_session = (
        ConversationSession.objects.filter(
            channel=channel,
            customer_key=msg.customer_key,
            window_expires_at__gte=timezone.now(),
        )
        .select_related("interaction")
        .order_by("-window_expires_at")
        .first()
    )
    if open_session is not None and not open_session.interaction.is_terminal:
        return open_session.interaction

    provider_call_id = f"msg:{channel.id}:{msg.customer_key}"[:255]
    existing = (
        Interaction.objects.filter(
            organisation=channel.organisation,
            channel_connection=channel.channel_connection,
            provider_call_id=provider_call_id,
            status__in=[
                Interaction.Status.CREATED,
                Interaction.Status.ACTIVE,
                Interaction.Status.IN_PROGRESS,
                Interaction.Status.QUEUED,
                Interaction.Status.ROUTING,
            ],
        )
        .order_by("-created_at")
        .first()
    )
    if existing is not None:
        return existing

    return Interaction.objects.create(
        organisation=channel.organisation,
        contact_centre=channel.contact_centre,
        channel_connection=channel.channel_connection,
        channel=channel.channel_type,
        direction=Interaction.Direction.INBOUND,
        provider_call_id=provider_call_id,
        customer_ref=msg.customer_key[:255],
        from_number=msg.customer_key[:32],
        to_number=(channel.display_address or channel.phone_number_id)[:32],
        status=Interaction.Status.ACTIVE,
        started_at=timezone.now(),
        answered_at=timezone.now(),
        metadata={"messaging_channel_id": str(channel.id)},
    )


async def _store_media(
    *,
    channel: MessagingChannel,
    message: Message,
    msg: CanonicalInboundMessage,
) -> None:
    if not msg.media:
        return
    token = ""
    if channel.access_token_vault_ref:
        try:
            secrets = await aload_secret(
                organisation_id=channel.organisation_id,
                ref=channel.access_token_vault_ref,
            )
            token = str(secrets.get("access_token") or "")
        except Exception:
            logger.exception("vault load failed for media fetch")
            return
    adapter = get_adapter(channel.provider_type)
    for item in msg.media:
        media_id = str(item.get("id") or "")
        if not media_id:
            continue
        content = b""
        mime = str(item.get("mime_type") or "application/octet-stream")
        if isinstance(adapter, MetaCloudMessagingAdapter) and token:
            try:
                content, mime = await adapter.fetch_media(
                    media_id=media_id, access_token=token
                )
            except Exception:
                logger.exception("media fetch failed id=%s", media_id)
                continue
        await media_svc.store_message_bytes(
            organisation_id=channel.organisation_id,
            message=message,
            content=content,
            mime_type=mime,
            provider_media_id=media_id,
        )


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

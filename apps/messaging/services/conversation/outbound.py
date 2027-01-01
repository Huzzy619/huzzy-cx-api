"""Outbound message send via adapter (called from Temporal Activity / internal API)."""

import logging
from uuid import UUID

import httpx
from django.conf import settings
from django.db import IntegrityError
from django.utils import timezone

from apps.billing.services.plans.entitlements import require_plan_entitlement
from apps.common.exceptions import KoraError, NotFoundError, ValidationError
from apps.integrations.services.security.vault import aload_secret
from apps.interactions.models import Interaction
from apps.messaging.models import Message, MessagingChannel
from apps.messaging.ports import CanonicalOutboundMessage, OutboundResult
from apps.messaging.registry import get_adapter
from apps.messaging.services.conversation import sessions as session_svc
from apps.notifications.messaging.phone_guard import blocked_reason

logger = logging.getLogger(__name__)


async def send_outbound(
    *,
    organisation_id: UUID,
    interaction_id: UUID,
    body: str = "",
    template_name: str | None = None,
    template_locale: str = "en",
    template_components: list | None = None,
    idempotency_key: str = "",
    upload=None,
) -> dict:
    """``upload``: a desk ``PendingUpload`` (image or PDF); ``body`` is its caption.

    Reusing an ``idempotency_key`` sends again only when the earlier attempt
    certainly never reached the customer (see ``_never_accepted``).
    """

    interaction = await Interaction.objects.filter(
        pk=interaction_id, organisation_id=organisation_id
    ).afirst()
    if interaction is None:
        raise NotFoundError("Interaction not found.")

    channel = await channel_for(interaction, organisation_id=organisation_id)
    await _require_channel_entitlement(channel, organisation_id=organisation_id)

    customer_key = interaction.customer_ref or interaction.from_number
    if not customer_key:
        raise ValidationError("Interaction has no customer key.")

    await _require_open_window(channel, customer_key, template_name=template_name)

    key = (idempotency_key or "").strip()
    existing = None

    if key:
        existing = await Message.objects.filter(
            organisation_id=organisation_id, idempotency_key=key
        ).afirst()
        if existing is not None and not _can_retry(existing, interaction):
            return _result(existing, duplicate=True)

    adapter = get_adapter(channel.provider_type)
    access_token, outbound_auth_header = await _channel_secrets(
        channel, organisation_id=organisation_id
    )

    if existing is None:
        message, claimed = await _queue_message(
            organisation_id=organisation_id,
            interaction=interaction,
            channel=channel,
            body=body or "",
            idempotency_key=key,
        )
    else:
        message, claimed = existing, await _claim_retry(existing, body=body or "")

    if not claimed:
        return _result(message, duplicate=True)

    suppressed = _sandbox_block_reason(channel, customer_key)
    if suppressed:
        await _mark_suppressed(message, suppressed)
        return _result(message, duplicate=False)

    channel_config = {
        "phone_number_id": channel.phone_number_id,
        "outbound_url": channel.outbound_url,
        "outbound_auth_header": outbound_auth_header,
        "api_version": settings.META_GRAPH_API_VERSION,
    }

    outbound = CanonicalOutboundMessage(
        to=customer_key,
        body=body or "",
        template_name=template_name,
        template_locale=template_locale or "en",
        template_components=template_components or [],
        idempotency_key=key or str(message.id),
    )

    sending = False

    try:
        if upload is not None:
            await _add_media(
                outbound,
                message=message,
                upload=upload,
                adapter=adapter,
                channel_config=channel_config,
                access_token=access_token,
            )

        sending = True

        result = await adapter.send_outbound(
            message=outbound,
            channel_config=channel_config,
            access_token=access_token,
        )
    except Exception as exc:
        # Otherwise it stays queued: the provider may have it.
        if not sending or _never_accepted(exc):
            await _mark_retryable(message)
        raise

    await _record_send_result(message, result)
    return _result(message, duplicate=False)


async def channel_for(
    interaction: Interaction, *, organisation_id: UUID
) -> MessagingChannel:
    """The channel the conversation came in on, else its connection's newest."""

    channels = MessagingChannel.objects.filter(organisation_id=organisation_id)
    channel_id = (interaction.metadata or {}).get("messaging_channel_id")
    channel = None

    if channel_id:
        channel = await channels.filter(pk=channel_id).afirst()

    if channel is None and interaction.channel_connection_id:
        channel = await (
            channels.filter(channel_connection_id=interaction.channel_connection_id)
            .order_by("-created_at")
            .afirst()
        )

    if channel is None:
        raise NotFoundError("Messaging channel not found for interaction.")

    return channel


async def _require_channel_entitlement(
    channel: MessagingChannel, *, organisation_id: UUID
) -> None:
    await require_plan_entitlement(
        organisation_id=organisation_id,
        entitlement=(
            "whatsapp_messaging"
            if channel.channel_type == MessagingChannel.ChannelType.WHATSAPP
            else "all_channels"
        ),
    )


async def _require_open_window(
    channel: MessagingChannel, customer_key: str, *, template_name: str | None
) -> None:
    freeform_ok = await session_svc.can_send_freeform(
        channel=channel, customer_key=customer_key
    )
    if not freeform_ok and not template_name:
        raise ValidationError(
            "Outside the 24-hour customer service window; a template is required."
        )


async def _channel_secrets(
    channel: MessagingChannel, *, organisation_id: UUID
) -> tuple[str, str]:
    """The channel's access token and outbound auth header; empty when unset."""

    if not channel.access_token_vault_ref:
        return "", ""

    secrets = await aload_secret(
        organisation_id=organisation_id, ref=channel.access_token_vault_ref
    )
    return (
        str(secrets.get("access_token") or ""),
        str(secrets.get("outbound_auth_header") or ""),
    )


def _sandbox_block_reason(channel: MessagingChannel, customer_key: str) -> str | None:
    # Only WhatsApp is addressed by phone number; web chat, Instagram and custom
    # channels use other customer keys and are never sandboxed.
    if channel.channel_type != MessagingChannel.ChannelType.WHATSAPP:
        return None
    return blocked_reason(customer_key)


async def _mark_suppressed(message: Message, reason: str) -> None:
    """Never reaches Meta or the tenant's webhook (see phone_guard).

    The message is kept, so the agent sees it in the thread, and marked failed
    with the reason.
    """

    logger.info(
        "outbound message blocked by phone guard message=%s reason=%s",
        message.id,
        reason,
    )

    message.status = Message.Status.FAILED
    message.raw = {"suppressed": reason, "provider_called": False}
    await message.asave(update_fields=["status", "raw", "updated_at"])


def _never_accepted(exc: Exception) -> bool:
    """Whether a failed send certainly did not reach the provider or was refused."""

    # Ours: refused before anything was sent (the channel has no address).
    if isinstance(exc, KoraError):
        return True
    if isinstance(exc, httpx.ConnectError | httpx.ConnectTimeout | httpx.PoolTimeout):
        return True

    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        # 408 and 409 can follow a send that did go through.
        return 400 <= status < 500 and status not in {408, 409}

    return False


async def _mark_retryable(message: Message) -> None:
    message.status = Message.Status.FAILED
    message.raw = {**(message.raw or {}), "retryable": True}
    await message.asave(update_fields=["status", "raw", "updated_at"])


def _can_retry(message: Message, interaction: Interaction) -> bool:
    return (
        message.interaction_id == interaction.id
        and message.status == Message.Status.FAILED
        and bool((message.raw or {}).get("retryable"))
    )


async def _claim_retry(message: Message, *, body: str) -> bool:
    """Queue a failed message again; only one of several retries wins."""

    raw = {key: value for key, value in message.raw.items() if key != "retryable"}
    claimed = await Message.objects.filter(
        pk=message.pk, status=Message.Status.FAILED, raw__retryable=True
    ).aupdate(
        status=Message.Status.QUEUED, body=body, raw=raw, updated_at=timezone.now()
    )

    await message.arefresh_from_db()

    return bool(claimed)


async def _add_media(
    outbound: CanonicalOutboundMessage,
    *,
    message: Message,
    upload,
    adapter,
    channel_config: dict,
    access_token: str,
) -> None:
    """Attach the upload: by provider media id if it takes uploads, else by URL."""

    from apps.messaging.services.attachments.desk_uploads import presign, read_object

    await attach_upload(message, upload)
    outbound.media_kind = upload.kind
    outbound.media_mime = upload.mime_type
    outbound.media_filename = upload.filename
    uploader = getattr(adapter, "upload_media", None)
    if uploader is None:
        outbound.media_url = presign(upload.object_key, 3600)
        return

    outbound.media_id = await uploader(
        content=await read_object(upload.object_key),
        mime_type=upload.mime_type,
        filename=upload.filename,
        channel_config=channel_config,
        access_token=access_token,
    )


async def _record_send_result(message: Message, result: OutboundResult) -> None:
    message.provider_message_id = result.provider_message_id[:128]
    message.status = (
        Message.Status.SENT if result.status == "sent" else Message.Status.FAILED
    )
    message.raw = {**(message.raw or {}), **(result.raw or {})}
    await message.asave(
        update_fields=["provider_message_id", "status", "raw", "updated_at"]
    )


async def _queue_message(
    *,
    organisation_id: UUID,
    interaction: Interaction,
    channel: MessagingChannel,
    body: str,
    idempotency_key: str,
) -> tuple[Message, bool]:
    try:
        message = await Message.objects.acreate(
            organisation_id=organisation_id,
            interaction=interaction,
            channel=channel,
            direction=Message.Direction.OUTBOUND,
            body=body,
            status=Message.Status.QUEUED,
            idempotency_key=idempotency_key,
        )
        return message, True
    except IntegrityError:
        existing = await Message.objects.filter(
            organisation_id=organisation_id, idempotency_key=idempotency_key
        ).afirst()
        if existing is None:
            raise

        return existing, False


def _result(message: Message, *, duplicate: bool) -> dict:
    return {
        "message_id": str(message.id),
        "provider_message_id": message.provider_message_id,
        "status": message.status,
        "duplicate": duplicate,
    }


async def attach_upload(message: Message, upload) -> None:
    """Record a desk upload as the message's asset (the stored object is reused)."""

    from apps.messaging.models import MessageAsset

    if await MessageAsset.objects.filter(message=message).aexists():
        return

    await MessageAsset.objects.acreate(
        organisation_id=message.organisation_id,
        message=message,
        object_key=upload.object_key,
        mime_type=upload.mime_type,
        size_bytes=upload.size_bytes,
    )

    raw = dict(message.raw or {})
    raw["attachment"] = {"filename": upload.filename, "kind": upload.kind}
    message.raw = raw
    await message.asave(update_fields=["raw", "updated_at"])

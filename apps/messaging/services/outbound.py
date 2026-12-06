"""Outbound message send via adapter (called from Temporal Activity / internal API)."""

import logging
from uuid import UUID

from django.db import IntegrityError

from apps.billing.services.entitlements import require_plan_entitlement
from apps.common.exceptions import NotFoundError, ValidationError
from apps.integrations.services.vault import aload_secret
from apps.interactions.models import Interaction
from apps.messaging.models import Message, MessagingChannel
from apps.messaging.ports import CanonicalOutboundMessage
from apps.messaging.registry import get_adapter
from apps.messaging.services import sessions as session_svc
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
    """``upload``: a desk ``PendingUpload`` (image or PDF); ``body`` is its caption."""

    interaction = await Interaction.objects.filter(
        pk=interaction_id, organisation_id=organisation_id
    ).afirst()
    if interaction is None:
        raise NotFoundError("Interaction not found.")

    channel_id = (interaction.metadata or {}).get("messaging_channel_id")
    channel = None
    if channel_id:
        channel = await MessagingChannel.objects.filter(
            pk=channel_id, organisation_id=organisation_id
        ).afirst()
    if channel is None and interaction.channel_connection_id:
        channel = await (
            MessagingChannel.objects.filter(
                channel_connection_id=interaction.channel_connection_id,
                organisation_id=organisation_id,
            )
            .order_by("-created_at")
            .afirst()
        )
    if channel is None:
        raise NotFoundError("Messaging channel not found for interaction.")
    await require_plan_entitlement(
        organisation_id=organisation_id,
        entitlement=(
            "whatsapp_messaging"
            if channel.channel_type == MessagingChannel.ChannelType.WHATSAPP
            else "all_channels"
        ),
    )

    customer_key = interaction.customer_ref or interaction.from_number
    if not customer_key:
        raise ValidationError("Interaction has no customer key.")

    freeform_ok = await session_svc.can_send_freeform(
        channel=channel, customer_key=customer_key
    )
    if not freeform_ok and not template_name:
        raise ValidationError(
            "Outside the 24-hour customer service window; a template is required."
        )

    key = (idempotency_key or "").strip()
    if key:
        existing = await Message.objects.filter(
            organisation_id=organisation_id, idempotency_key=key
        ).afirst()
        if existing is not None:
            return _result(existing, duplicate=True)

    adapter = get_adapter(channel.provider_type)
    access_token = ""
    outbound_auth_header = ""
    if channel.access_token_vault_ref:
        secrets = await aload_secret(
            organisation_id=organisation_id, ref=channel.access_token_vault_ref
        )
        access_token = str(secrets.get("access_token") or "")
        outbound_auth_header = str(secrets.get("outbound_auth_header") or "")

    message, created = await _queue_message(
        organisation_id=organisation_id,
        interaction=interaction,
        channel=channel,
        body=body or "",
        idempotency_key=key,
    )
    if not created:
        return _result(message, duplicate=True)

    # Only WhatsApp is addressed by phone number; web chat, Instagram and custom
    # channels use other customer keys and are never sandboxed.
    suppressed = (
        blocked_reason(customer_key)
        if channel.channel_type == MessagingChannel.ChannelType.WHATSAPP
        else None
    )
    if suppressed:
        # Never reaches Meta or the tenant's webhook (see phone_guard). The message is
        # kept, so the agent sees it in the thread, and marked failed with the reason.
        logger.info(
            "outbound message blocked by phone guard message=%s reason=%s",
            message.id,
            suppressed,
        )
        message.status = Message.Status.FAILED
        message.raw = {"suppressed": suppressed, "provider_called": False}
        await message.asave(update_fields=["status", "raw", "updated_at"])
        return _result(message, duplicate=False)

    channel_config = {
        "phone_number_id": channel.phone_number_id,
        "outbound_url": channel.outbound_url,
        "outbound_auth_header": outbound_auth_header,
        "api_version": "v21.0",
    }
    outbound = CanonicalOutboundMessage(
        to=customer_key,
        body=body or "",
        template_name=template_name,
        template_locale=template_locale or "en",
        template_components=template_components or [],
        idempotency_key=key or str(message.id),
    )
    if upload is not None:
        await attach_upload(message, upload)
        outbound.media_kind = upload.kind
        outbound.media_mime = upload.mime_type
        outbound.media_filename = upload.filename
        uploader = getattr(adapter, "upload_media", None)
        if uploader is not None:
            from apps.messaging.services.desk_uploads import read_object

            outbound.media_id = await uploader(
                content=await read_object(upload.object_key),
                mime_type=upload.mime_type,
                filename=upload.filename,
                channel_config=channel_config,
                access_token=access_token,
            )
        else:
            from apps.messaging.services.desk_uploads import presign

            outbound.media_url = presign(upload.object_key, 3600)
    result = await adapter.send_outbound(
        message=outbound,
        channel_config=channel_config,
        access_token=access_token,
    )
    message.provider_message_id = result.provider_message_id[:128]
    message.status = (
        Message.Status.SENT if result.status == "sent" else Message.Status.FAILED
    )
    message.raw = {**(message.raw or {}), **(result.raw or {})}
    await message.asave(
        update_fields=["provider_message_id", "status", "raw", "updated_at"]
    )
    return _result(message, duplicate=False)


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

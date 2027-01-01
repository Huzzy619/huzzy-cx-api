"""WhatsApp and other digital channels in the escalation desk (S21 · SPACE-17).

The desk reads one thread payload (messages, the 24-hour window, approved
templates) and sends through the S08 outbound path. Simulation conversations
never reach a real customer: their replies are stored as sent without calling
the provider, but the window rule still applies.
"""

from __future__ import annotations

import logging

from django.utils import timezone

from apps.billing.services.plans.entitlements import require_plan_entitlement
from apps.common.exceptions import (
    NotFoundError,
    ServiceUnavailableError,
    ValidationError,
)
from apps.interactions.models import Interaction
from apps.messaging.models import (
    ConversationSession,
    Message,
    MessageAsset,
    MessageTemplate,
    MessagingChannel,
)
from apps.messaging.services.conversation import sessions as session_svc
from apps.messaging.services.conversation.outbound import send_outbound
from apps.notifications.messaging.phone_guard import REASON_SANDBOX, REASON_TEST_NUMBER
from apps.routing.screen_pop import publish_workspace_frame

logger = logging.getLogger(__name__)

WINDOW_CLOSED = "Outside the 24-hour customer service window; a template is required."


async def _interaction(organisation_id, interaction_id) -> Interaction:
    interaction = await Interaction.objects.filter(
        pk=interaction_id, organisation_id=organisation_id
    ).afirst()
    if interaction is None:
        raise NotFoundError("Interaction not found.")

    return interaction


async def _channel(interaction: Interaction) -> MessagingChannel | None:
    channel_id = (interaction.metadata or {}).get("messaging_channel_id")
    qs = MessagingChannel.objects.filter(organisation_id=interaction.organisation_id)

    if channel_id:
        return await qs.filter(pk=channel_id).afirst()

    if interaction.channel_connection_id:
        return await (
            qs.filter(channel_connection_id=interaction.channel_connection_id)
            .order_by("-created_at")
            .afirst()
        )

    return None


def _customer_key(interaction: Interaction) -> str:
    return interaction.customer_ref or interaction.from_number or ""


async def _window(channel: MessagingChannel, interaction: Interaction) -> dict:
    session = await (
        ConversationSession.objects.filter(
            channel=channel, customer_key=_customer_key(interaction)
        )
        .order_by("-window_expires_at")
        .afirst()
    )

    uses_window = channel.provider_type == MessagingChannel.ProviderType.META_CLOUD
    expires = session.window_expires_at if session else None

    return {
        "window_applies": uses_window,
        "window_expires_at": expires.isoformat() if expires else None,
        "window_open": (not uses_window) or bool(session and session.is_open),
    }


def _kind(mime: str) -> str:
    head = (mime or "").split("/")[0]
    if head in {"image", "audio", "video"}:
        return head

    return "document" if mime == "application/pdf" else "file"


# Why a message failed, in words an agent can act on (M06 delivery states).
FAILURE_TEXT = {
    REASON_SANDBOX: "Not sent: this number isn't on the test allowlist.",
    REASON_TEST_NUMBER: "Not sent: test numbers never receive messages.",
}


def _voice_note_text(raw) -> str:
    transcript = raw.get("transcript") if isinstance(raw, dict) else None
    return str(transcript.get("text") or "") if isinstance(transcript, dict) else ""


def _message(row: Message, assets: list[MessageAsset]) -> dict:
    """One message as the desk shows it, with its files and the reason it failed.

    A message we held back ourselves, such as one to a test number, says so instead
    of a plain "Not delivered."
    """

    raw = row.raw or {}
    attachment = raw.get("attachment") if isinstance(raw, dict) else None
    filename = (
        (attachment or {}).get("filename", "") if isinstance(attachment, dict) else ""
    )
    error = None

    if row.status == Message.Status.FAILED:
        suppressed = raw.get("suppressed") if isinstance(raw, dict) else None
        error = FAILURE_TEXT.get(str(suppressed), "Not delivered.")

    return {
        "id": str(row.id),
        "direction": row.direction,
        "body": row.body,
        "transcript": _voice_note_text(raw),
        "status": row.status,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "attachments": [
            {
                "id": str(asset.id),
                "kind": _kind(asset.mime_type),
                "mime_type": asset.mime_type,
                "size_bytes": asset.size_bytes,
                "filename": filename,
            }
            for asset in assets
        ],
        "error": error,
    }


async def conversation_for_desk(*, organisation_id, interaction_id) -> dict:
    interaction = await _interaction(organisation_id, interaction_id)
    channel = await _channel(interaction)
    if channel is None:
        return {
            "interaction_id": str(interaction.id),
            "channel": interaction.channel,
            "messaging": False,
            "messages": [],
            "templates": [],
            "window_applies": False,
            "window_open": False,
            "window_expires_at": None,
        }

    rows = [
        row
        async for row in Message.objects.filter(interaction=interaction).order_by(
            "created_at"
        )
    ]

    assets: dict = {}
    async for asset in MessageAsset.objects.filter(
        message_id__in=[row.id for row in rows]
    ).order_by("created_at"):
        assets.setdefault(asset.message_id, []).append(asset)

    messages = [_message(row, assets.get(row.id, [])) for row in rows]

    templates = [
        {"id": str(t.id), "name": t.name, "locale": t.locale}
        async for t in MessageTemplate.objects.filter(
            channel=channel, status="approved"
        ).order_by("name")
    ]

    return {
        "interaction_id": str(interaction.id),
        "channel": interaction.channel,
        "messaging": True,
        "messages": messages,
        "templates": templates,
        **(await _window(channel, interaction)),
    }


async def send_from_desk(
    *,
    organisation_id,
    interaction_id,
    body: str = "",
    template_name: str | None = None,
    idempotency_key: str = "",
    upload_id: str | None = None,
) -> dict:
    """Send an agent's reply, template or file to the customer.

    An upload cannot go with a template. Simulated conversations take their own
    path, which stores the message without calling a provider. The upload is
    forgotten only after the send worked, so the agent can try again.
    """

    from apps.messaging.services.attachments.desk_uploads import (
        forget_upload,
        take_upload,
    )

    interaction = await _interaction(organisation_id, interaction_id)
    body = (body or "").strip()
    upload = None

    if upload_id:
        if template_name:
            raise ValidationError("Templates can't carry an attachment.")
        upload = await take_upload(
            upload_id=upload_id,
            organisation_id=organisation_id,
            interaction_id=interaction.id,
        )

    if not body and not template_name and upload is None:
        raise ValidationError("Write a message or choose a template.")

    if interaction.is_simulation:
        result = await _send_simulated(
            interaction,
            body=body,
            template_name=template_name,
            key=idempotency_key,
            upload=upload,
        )
    else:
        try:
            result = await send_outbound(
                organisation_id=interaction.organisation_id,
                interaction_id=interaction.id,
                body=body,
                template_name=template_name,
                idempotency_key=idempotency_key,
                upload=upload,
            )
        except ValidationError, NotFoundError:
            if template_name is None:
                logger.info("desk reply blocked by the 24h window")
            raise
        except Exception as exc:  # noqa: BLE001 - provider down: say so, don't 500
            logger.exception("desk send failed for %s", interaction.id)
            raise ServiceUnavailableError(
                "The message wasn’t sent. The channel provider didn’t respond."
            ) from exc

    if upload is not None:
        await forget_upload(upload.upload_id)

    await publish_workspace_frame(
        organisation_id=interaction.organisation_id,
        frame="interaction.updated",
        payload={"interaction_id": str(interaction.id), "reason": "message"},
    )

    return result


async def _send_simulated(
    interaction: Interaction,
    *,
    body: str,
    template_name: str | None,
    key: str,
    upload=None,
) -> dict:
    """Store a reply in a practice conversation without contacting a provider.

    It applies the same plan and 24-hour window rules as a real send, so practice
    behaves like the real thing. A repeated key returns the first message.
    """

    channel = await _channel(interaction)
    if channel is None:
        raise NotFoundError("Messaging channel not found for interaction.")

    await require_plan_entitlement(
        organisation_id=interaction.organisation_id,
        entitlement=(
            "whatsapp_messaging"
            if channel.channel_type == MessagingChannel.ChannelType.WHATSAPP
            else "all_channels"
        ),
    )

    if not template_name and not await session_svc.can_send_freeform(
        channel=channel, customer_key=_customer_key(interaction)
    ):
        logger.info("desk reply blocked by the 24h window (simulation)")
        raise ValidationError(WINDOW_CLOSED)

    if key:
        existing = await Message.objects.filter(
            organisation_id=interaction.organisation_id, idempotency_key=key
        ).afirst()
        if existing is not None:
            return {
                "message_id": str(existing.id),
                "status": existing.status,
                "duplicate": True,
            }

    row = await Message.objects.acreate(
        organisation_id=interaction.organisation_id,
        interaction=interaction,
        channel=channel,
        direction=Message.Direction.OUTBOUND,
        body=body or (f"[template: {template_name}]" if template_name else ""),
        status=Message.Status.SENT,
        idempotency_key=key,
        raw={
            "simulation": True,
            "template": template_name,
            "at": timezone.now().isoformat(),
        },
    )

    if upload is not None:
        from apps.messaging.services.conversation.outbound import attach_upload

        await attach_upload(row, upload)

    return {"message_id": str(row.id), "status": row.status, "duplicate": False}


async def attachment_url(*, organisation_id, interaction_id, asset_id) -> dict:
    """A short-lived link to one message attachment of this interaction."""

    from apps.messaging.services.attachments.desk_uploads import presign

    asset = await MessageAsset.objects.filter(
        pk=asset_id,
        organisation_id=organisation_id,
        message__interaction_id=interaction_id,
    ).afirst()
    if asset is None or not asset.object_key:
        raise NotFoundError("Attachment not found.")

    url = presign(asset.object_key, ATTACHMENT_URL_SECONDS)
    if not url:
        raise ServiceUnavailableError("Attachments are unavailable right now.")

    return {
        "url": url,
        "mime_type": asset.mime_type,
        "expires_in": ATTACHMENT_URL_SECONDS,
    }


ATTACHMENT_URL_SECONDS = 300

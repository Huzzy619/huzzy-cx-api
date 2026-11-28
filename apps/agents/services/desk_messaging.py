"""WhatsApp and other digital channels in the escalation desk (S21 · SPACE-17).

The desk reads one thread payload (messages, the 24-hour window, approved
templates) and sends through the S08 outbound path. Simulation conversations
never reach a real customer: their replies are stored as sent without calling
the provider, but the window rule still applies.
"""

from __future__ import annotations

import logging

from django.utils import timezone

from apps.billing.services.entitlements import require_plan_entitlement
from apps.common.exceptions import (
    NotFoundError,
    ServiceUnavailableError,
    ValidationError,
)
from apps.interactions.models import Interaction
from apps.messaging.models import (
    ConversationSession,
    Message,
    MessageTemplate,
    MessagingChannel,
)
from apps.messaging.services import sessions as session_svc
from apps.messaging.services.outbound import send_outbound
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


def _message(row: Message) -> dict:
    return {
        "id": str(row.id),
        "direction": row.direction,
        "body": row.body,
        "status": row.status,
        "created_at": row.created_at.isoformat() if row.created_at else None,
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
    messages = [
        _message(row)
        async for row in Message.objects.filter(interaction=interaction).order_by(
            "created_at"
        )
    ]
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
) -> dict:
    interaction = await _interaction(organisation_id, interaction_id)
    body = (body or "").strip()
    if not body and not template_name:
        raise ValidationError("Write a message or choose a template.")
    if interaction.is_simulation:
        result = await _send_simulated(
            interaction, body=body, template_name=template_name, key=idempotency_key
        )
    else:
        try:
            result = await send_outbound(
                organisation_id=interaction.organisation_id,
                interaction_id=interaction.id,
                body=body,
                template_name=template_name,
                idempotency_key=idempotency_key,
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
    await publish_workspace_frame(
        organisation_id=interaction.organisation_id,
        frame="interaction.updated",
        payload={"interaction_id": str(interaction.id), "reason": "message"},
    )
    return result


async def _send_simulated(
    interaction: Interaction, *, body: str, template_name: str | None, key: str
) -> dict:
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
        body=body or f"[template: {template_name}]",
        status=Message.Status.SENT,
        idempotency_key=key,
        raw={
            "simulation": True,
            "template": template_name,
            "at": timezone.now().isoformat(),
        },
    )
    return {"message_id": str(row.id), "status": row.status, "duplicate": False}

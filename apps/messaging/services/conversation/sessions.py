"""Conversation session window (24h Meta CS window)."""

from datetime import timedelta

from django.utils import timezone

from apps.messaging.models import ConversationSession, MessagingChannel

META_WINDOW = timedelta(hours=24)


def open_or_extend_session(
    *,
    channel: MessagingChannel,
    interaction,
    customer_key: str,
    from_customer: bool = True,
) -> ConversationSession:
    """Keep the window in which we may write freely to this customer.

    Only a message from the customer opens or extends it, never one from us.
    """

    now = timezone.now()

    session = (
        ConversationSession.objects.filter(
            channel=channel,
            customer_key=customer_key,
            interaction=interaction,
        )
        .order_by("-window_expires_at")
        .first()
    )

    if session is None or (from_customer and not session.is_open):
        expires = now + META_WINDOW if _uses_window(channel) else now + META_WINDOW
        return ConversationSession.objects.create(
            organisation=channel.organisation,
            channel=channel,
            interaction=interaction,
            customer_key=customer_key,
            window_started_at=now,
            window_expires_at=expires,
            last_customer_message_at=now if from_customer else None,
        )

    if from_customer and _uses_window(channel):
        session.window_expires_at = now + META_WINDOW
        session.last_customer_message_at = now
        session.save(
            update_fields=[
                "window_expires_at",
                "last_customer_message_at",
                "updated_at",
            ]
        )

    return session


async def can_send_freeform(*, channel: MessagingChannel, customer_key: str) -> bool:
    if not _uses_window(channel):
        return True

    session = await (
        ConversationSession.objects.filter(channel=channel, customer_key=customer_key)
        .order_by("-window_expires_at")
        .afirst()
    )
    return bool(session and session.is_open)


def _uses_window(channel: MessagingChannel) -> bool:
    return channel.provider_type == MessagingChannel.ProviderType.META_CLOUD

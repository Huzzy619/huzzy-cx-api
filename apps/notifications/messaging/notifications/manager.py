"""Fan one notification out to its channels.

Each allowed channel gets a ``MessageLog`` row and a Celery delivery task. The
task carries the template context; the log row never does.
"""

import logging
from typing import Any
from uuid import UUID

from asgiref.sync import sync_to_async
from django.utils import timezone

from apps.notifications.messaging.email.guard import (
    is_reserved_address,
    suppression_enabled,
)
from apps.notifications.messaging.enums import NotificationChannel
from apps.notifications.messaging.exceptions import (
    ProviderNotConfiguredError,
    RecipientSuppressed,
)
from apps.notifications.messaging.notifications.observers import (
    OBSERVER_TYPES,
    NotificationObserver,
    build_observer,
)
from apps.notifications.messaging.notifications.schema import (
    EmailConfig,
    PushConfig,
    SMSConfig,
    WhatsAppConfig,
)
from apps.notifications.models import MessageLog, NotificationPreference

logger = logging.getLogger(__name__)


class NotificationManager:
    """Dispatches one message to every registered observer.

    User opt-outs are respected unless ``bypass_preferences`` is set, which
    security messages (codes, resets, sign-in alerts) always use.
    """

    def __init__(self, user_id: UUID | str | None, organisation_id=None) -> None:
        self.user_id = user_id
        self.organisation_id = organisation_id
        self.observers: list[tuple[NotificationObserver, dict]] = []

    def add_observer(self, observer: NotificationObserver, config: dict) -> None:
        self.observers.append((observer, config))

    async def _opted_out(self) -> set[NotificationChannel]:
        if not self.user_id:
            return set()

        rows = NotificationPreference.objects.filter(user_id=self.user_id)

        if self.organisation_id:
            rows = rows.filter(organisation_id=self.organisation_id)

        opted: set[NotificationChannel] = set()
        async for row in rows:
            if row.email_opt_out:
                opted.add(NotificationChannel.EMAIL)
            if row.sms_opt_out:
                opted.add(NotificationChannel.SMS)

        return opted

    async def dispatch_notifications(
        self,
        *,
        contact: str | None,
        data: dict[str, Any],
        bypass_preferences: bool = False,
        dedupe_key: str = "",
    ) -> list[MessageLog]:
        """Log and queue one message on each chosen channel.

        A channel that is skipped still gets a log row with the reason, so support can
        see why nothing arrived. ``dedupe_key`` stops the same message going twice on a
        channel. ``bypass_preferences`` is for messages people cannot turn off, such as
        codes.
        """

        from workers.notification_tasks import deliver_message

        opted_out = set() if bypass_preferences else await self._opted_out()
        logs: list[MessageLog] = []
        for observer, config in self.observers:
            channel = observer.channel

            if dedupe_key:
                existing = await MessageLog.objects.filter(
                    dedupe_key=dedupe_key,
                    channel=channel,
                    status__in=[MessageLog.Status.QUEUED, MessageLog.Status.SENT],
                ).afirst()
                if existing is not None:
                    logs.append(existing)
                    continue

            log = MessageLog(
                organisation_id=self.organisation_id,
                user_id=self.user_id,
                channel=channel,
                recipient=(contact or "")[:255],
                template=observer.template[:120],
                subject=(observer.subject or "")[:255],
                dedupe_key=dedupe_key[:200],
            )

            skip = ""

            if channel in opted_out:
                skip = "opt-out"
            elif not contact:
                skip = "no-contact"

            if skip:
                log.status = MessageLog.Status.SKIPPED
                log.provider = skip
                await log.asave()
                logs.append(log)
                continue

            await log.asave()
            logs.append(log)

            logger.info(
                "notification delivery queued log_id=%s channel=%s",
                log.id,
                channel,
            )

            await sync_to_async(deliver_message.delay)(
                str(log.id), str(channel), contact, config, data
            )

        return logs


async def send_notification(
    user_id: UUID | str | None,
    data: dict[str, Any],
    contact: str | None = None,
    channels: set[NotificationChannel] | None = None,
    email_config: EmailConfig | None = None,
    sms_config: SMSConfig | None = None,
    push_config: PushConfig | None = None,
    whatsapp_config: WhatsAppConfig | None = None,
    bypass_preferences: bool = False,
    *,
    organisation_id=None,
    dedupe_key: str = "",
) -> list[MessageLog]:
    """Send one message to a user on the requested channels (email by default).

    Example::

        await send_notification(
            user_id=user.id,
            contact=user.email,
            data={"first_name": "Ada", "code": "123456"},
            email_config=EmailConfig(template="auth/login_otp", subject="..."),
            bypass_preferences=True,
        )
    """

    channels = channels or {NotificationChannel.EMAIL}

    configs = {
        NotificationChannel.EMAIL: email_config,
        NotificationChannel.SMS: sms_config,
        NotificationChannel.PUSH: push_config,
        NotificationChannel.WHATSAPP: whatsapp_config,
    }
    for channel in channels:
        if configs.get(channel) is None:
            raise ValueError(f"Configuration for channel {channel} is required.")

    manager = NotificationManager(user_id=user_id, organisation_id=organisation_id)
    for channel in sorted(channels):
        config = configs[channel]
        observer_class, _config_class = OBSERVER_TYPES[channel]
        manager.add_observer(observer_class(config), config.model_dump())

    return await manager.dispatch_notifications(
        contact=contact,
        data=data,
        bypass_preferences=bypass_preferences,
        dedupe_key=dedupe_key,
    )


def deliver_now(
    *, log_id: str, channel: str, contact: str, config: dict, data: dict
) -> MessageLog | None:
    """Send one queued message. Raises ``ProviderError`` for retryable failures."""

    log = MessageLog.objects.filter(pk=log_id).first()
    # Only a queued message is sent. A pending Celery retry must not resend one that was
    # already sent, skipped or cancelled (failed) in the meantime.
    if log is not None and log.status != MessageLog.Status.QUEUED:
        return log

    if (
        channel == NotificationChannel.EMAIL
        and suppression_enabled()
        and is_reserved_address(contact)
    ):
        MessageLog.objects.filter(pk=log_id).update(
            status=MessageLog.Status.SKIPPED,
            provider="test-domain",
            error="Reserved test domain; not sent to a provider.",
            updated_at=timezone.now(),
        )

        logger.info("notification skipped for reserved test domain log_id=%s", log_id)
        return MessageLog.objects.filter(pk=log_id).first()

    observer = build_observer(channel, config)
    logger.info(
        "notification provider attempt log_id=%s channel=%s provider=%s",
        log_id,
        channel,
        getattr(observer, "name", "configured"),
    )

    MessageLog.objects.filter(pk=log_id).update(
        attempts=(log.attempts + 1) if log else 1
    )

    try:
        provider, message_id = observer.notify(contact, data)
    except RecipientSuppressed as exc:
        MessageLog.objects.filter(pk=log_id).update(
            status=MessageLog.Status.SKIPPED,
            provider=exc.reason[:40],
            error="Recipient blocked by the phone guard; not sent to a provider.",
            updated_at=timezone.now(),
        )

        logger.info(
            "notification skipped by phone guard log_id=%s reason=%s",
            log_id,
            exc.reason,
        )
        return MessageLog.objects.filter(pk=log_id).first()
    except ProviderNotConfiguredError as exc:
        mark_failed(log_id, str(exc))
        logger.error("messaging provider not configured channel=%s", channel)
        return MessageLog.objects.filter(pk=log_id).first()
    except Exception:
        logger.exception(
            "notification provider raised log_id=%s channel=%s",
            log_id,
            channel,
        )
        raise

    MessageLog.objects.filter(pk=log_id).update(
        status=MessageLog.Status.SENT,
        provider=provider[:40],
        provider_message_id=(message_id or "")[:255],
        error="",
        sent_at=timezone.now(),
        updated_at=timezone.now(),
    )

    return MessageLog.objects.filter(pk=log_id).first()


def mark_failed(log_id: str, error: str) -> None:
    MessageLog.objects.filter(pk=log_id).update(
        status=MessageLog.Status.FAILED,
        error=error[:2000],
        updated_at=timezone.now(),
    )

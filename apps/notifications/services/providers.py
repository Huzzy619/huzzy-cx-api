"""SMS and email delivery for rule-driven alerts.

Both go through the messaging factories, so the provider is picked by
``SMS_PROVIDER`` and ``EMAIL_PROVIDER``. WebPush stays skipped until a
subscription exists.
"""

from __future__ import annotations

from apps.notifications.messaging.email.mail import EmailSenderFactory
from apps.notifications.messaging.exceptions import ProviderError
from apps.notifications.messaging.sms.factory import SMSProviderFactory

__all__ = ["ProviderError", "send_email", "send_sms"]


async def send_sms(*, to: str, body: str) -> tuple[str, str]:
    gateway = SMSProviderFactory.get_sms_provider()
    return gateway.name, await gateway.send_sms_async(to=to, text=body)


async def send_email(
    *, to: str, subject: str, body: str, context: dict | None = None
) -> tuple[str, str]:
    gateway = EmailSenderFactory.get_email_provider()
    message_id = await gateway.asend_email(
        subject=subject,
        recipient_list=[to],
        context={"title": subject, "body": body, **(context or {})},
        template_file_name="alerts/alert",
    )
    return gateway.name, message_id

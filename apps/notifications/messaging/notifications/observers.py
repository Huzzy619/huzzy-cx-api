"""One observer per channel. Each sends through its factory's provider."""

from __future__ import annotations

from typing import Any, Protocol

from django.template import engines
from django.template.loader import render_to_string

from apps.notifications.messaging.context import with_brand
from apps.notifications.messaging.email.mail import EmailSenderFactory
from apps.notifications.messaging.enums import NotificationChannel
from apps.notifications.messaging.notifications.schema import (
    EmailConfig,
    PushConfig,
    SMSConfig,
    WhatsAppConfig,
)
from apps.notifications.messaging.push.factory import PushNotificationSenderFactory
from apps.notifications.messaging.sms.factory import SMSProviderFactory
from apps.notifications.messaging.whatsapp.factory import WhatsAppSenderFactory


def render_text(message: str, data: dict[str, Any]) -> str:
    template = engines["django"].from_string(
        "{% autoescape off %}" + message + "{% endautoescape %}"
    )
    return template.render(with_brand(data)).strip()


def render_sms(config: SMSConfig, data: dict[str, Any]) -> str:
    if config.template:
        return render_to_string(f"sms/{config.template}.txt", with_brand(data)).strip()
    return render_text(config.message or "", data)


class NotificationObserver(Protocol):
    channel: NotificationChannel
    template: str
    subject: str

    def notify(self, contact: str, data: dict[str, Any]) -> tuple[str, str]: ...


class EmailObserver:
    channel = NotificationChannel.EMAIL

    def __init__(self, config: EmailConfig) -> None:
        self.config = config
        self.template = config.template
        self.subject = config.subject

    def notify(self, contact: str, data: dict[str, Any]) -> tuple[str, str]:
        gateway = EmailSenderFactory.get_email_provider()
        message_id = gateway.send_email(
            subject=self.config.subject,
            recipient_list=[contact],
            context=data,
            template_file_name=self.config.template,
            html_content=self.config.html_content,
            from_name=self.config.from_name,
            reply_to_email=self.config.reply_to_email,
            reply_to_name=self.config.reply_to_name,
            client_reference=self.config.client_reference,
        )
        return gateway.name, message_id


class SMSObserver:
    channel = NotificationChannel.SMS

    def __init__(self, config: SMSConfig) -> None:
        self.config = config
        self.template = f"sms/{config.template}" if config.template else "sms/inline"
        self.subject = ""

    def notify(self, contact: str, data: dict[str, Any]) -> tuple[str, str]:
        gateway = SMSProviderFactory.get_sms_provider()
        message_id = gateway.send_sms(to=contact, text=render_sms(self.config, data))
        return gateway.name, message_id


class WhatsAppObserver:
    channel = NotificationChannel.WHATSAPP

    def __init__(self, config: WhatsAppConfig) -> None:
        self.config = config
        self.template = "whatsapp/inline"
        self.subject = ""

    def notify(self, contact: str, data: dict[str, Any]) -> tuple[str, str]:
        gateway = WhatsAppSenderFactory.get_whatsapp_provider()
        text = render_text(self.config.message, data)
        message_id = gateway.send_message(text, contact)
        return gateway.name, message_id


class PushObserver:
    channel = NotificationChannel.PUSH

    def __init__(self, config: PushConfig) -> None:
        self.config = config
        self.template = "push/inline"
        self.subject = config.title

    def notify(self, contact: str, data: dict[str, Any]) -> tuple[str, str]:
        gateway = PushNotificationSenderFactory.get_push_provider()
        tokens = [token for token in contact.split(",") if token]
        rendered = PushConfig(
            title=render_text(self.config.title, data),
            text=render_text(self.config.text, data),
            extra_data=self.config.extra_data,
        )
        ids = gateway.send_push_notification(tokens, rendered)
        return gateway.name, ",".join(ids)


OBSERVER_TYPES = {
    NotificationChannel.EMAIL: (EmailObserver, EmailConfig),
    NotificationChannel.SMS: (SMSObserver, SMSConfig),
    NotificationChannel.WHATSAPP: (WhatsAppObserver, WhatsAppConfig),
    NotificationChannel.PUSH: (PushObserver, PushConfig),
}


def build_observer(channel: str, config: dict[str, Any]):
    observer_class, config_class = OBSERVER_TYPES[NotificationChannel(channel)]
    return observer_class(config_class(**config))

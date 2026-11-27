"""The test suite must not reach real third-party services.

A developer's `.env` holds live keys. When test settings let them through, the
suite sends real email and uses up provider quotas.
"""

import os

import pytest
from django.conf import settings

from apps.notifications.messaging.email.mail import EmailSenderFactory
from apps.notifications.messaging.push.factory import PushNotificationSenderFactory
from apps.notifications.messaging.sms.factory import SMSProviderFactory
from apps.notifications.messaging.whatsapp.factory import WhatsAppSenderFactory

OUTBOUND_CREDENTIALS = (
    "MAILERSEND_API_KEY",
    "ZEPTO_API_KEY",
    "RESEND_API_KEY",
    "EMAIL_PASSWORD",
    "TERMII_API_KEY",
    "TWILIO_ACCOUNT_SID",
    "TWILIO_AUTH_TOKEN",
    "FCM_JSON_STR",
    "PAYSTACK_SECRET_KEY",
    "LANGSMITH_API_KEY",
    "LOGFIRE_TOKEN",
    "SVIX_AUTH_TOKEN",
    "TYPESAFE_API_KEY",
    "MILVUS_TOKEN",
    "AI_MODEL",
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "GOOGLE_API_KEY",
    "LAGO_API_KEY",
)


@pytest.mark.parametrize("name", OUTBOUND_CREDENTIALS)
def test_no_outbound_credential_is_visible(name):
    # Report the name only: an assertion on the value would print a live key.
    assert not bool(getattr(settings, name, "")), f"{name} leaks into tests"


def test_messaging_providers_are_console_only():
    names = {
        "email": EmailSenderFactory.get_email_provider().name,
        "sms": SMSProviderFactory.get_sms_provider().name,
        "whatsapp": WhatsAppSenderFactory.get_whatsapp_provider().name,
        "push": PushNotificationSenderFactory.get_push_provider().name,
    }
    assert names == {key: "console" for key in names}


def test_tracing_is_not_exported():
    assert settings.LANGSMITH_TRACING is False
    for name in ("LANGSMITH_TRACING", "LANGCHAIN_TRACING_V2"):
        assert os.environ.get(name, "false").lower() != "true"

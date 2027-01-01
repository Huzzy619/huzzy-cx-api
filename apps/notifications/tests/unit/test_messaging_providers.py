"""Email, SMS and push providers and their factories."""

import asyncio
import json
from unittest import mock

import httpx
import pytest
import respx
from django.test import override_settings

from apps.notifications.messaging.email.handlers.console_sender import (
    ConsoleEmailSender,
)
from apps.notifications.messaging.email.handlers.console_sender import (
    outbox as email_outbox,
)
from apps.notifications.messaging.email.handlers.gmail_sender import GmailSender
from apps.notifications.messaging.email.handlers.mailersend_sender import MailerSender
from apps.notifications.messaging.email.handlers.resend_sender import ResendSender
from apps.notifications.messaging.email.handlers.zepto_sender import ZeptoSender
from apps.notifications.messaging.email.mail import EmailSenderFactory
from apps.notifications.messaging.exceptions import (
    ProviderError,
    ProviderNotConfiguredError,
)
from apps.notifications.messaging.push.factory import PushNotificationSenderFactory
from apps.notifications.messaging.push.handlers.console import ConsolePushHandler
from apps.notifications.messaging.push.handlers.firebase_push import FirebasePushHandler
from apps.notifications.messaging.sms.factory import SMSProviderFactory
from apps.notifications.messaging.sms.handlers.console import ConsoleSMS
from apps.notifications.messaging.sms.handlers.termii import TermiiSMS
from apps.notifications.messaging.sms.handlers.twilio import TwilioSMS
from apps.notifications.messaging.whatsapp.factory import WhatsAppSenderFactory

pytestmark = pytest.mark.unit

SENDER = dict(DEFAULT_FROM_EMAIL="hello@kora.test", DEFAULT_FROM_NAME="Kora CX")


def _send(sender, **extra):
    return sender.send_email(
        subject="Your code",
        recipient_list=["ada@example.com"],
        html_content="<p>Hi</p>",
        text_content="Hi",
        **extra,
    )


@pytest.mark.parametrize(
    ("provider", "expected"),
    [
        ("zepto", ZeptoSender),
        ("mailersend", MailerSender),
        ("gmail", GmailSender),
        ("resend", ResendSender),
        ("console", ConsoleEmailSender),
    ],
)
def test_email_factory_resolves_each_provider(provider, expected):
    assert isinstance(EmailSenderFactory.get_email_provider(provider), expected)


def test_email_factory_uses_setting_and_rejects_unknown():
    with override_settings(EMAIL_PROVIDER="resend"):
        assert isinstance(EmailSenderFactory.get_email_provider(), ResendSender)
    with pytest.raises(NotImplementedError):
        EmailSenderFactory.get_email_provider("carrier-pigeon")


@override_settings(ZEPTO_API_KEY="zk", **SENDER)
def test_zepto_posts_the_expected_payload():
    with respx.mock:
        route = respx.post(ZeptoSender.API_URL).mock(
            return_value=httpx.Response(201, json={"request_id": "zp-1"})
        )
        message_id = _send(ZeptoSender(), client_reference="ref-1")

    assert message_id == "zp-1"
    request = route.calls.last.request
    assert request.headers["authorization"] == "Zoho-enczapikey zk"
    body = json.loads(request.content)
    assert body["to"] == [{"email_address": {"address": "ada@example.com"}}]
    assert body["from"] == {"name": "Kora CX", "address": "hello@kora.test"}
    assert body["htmlbody"] == "<p>Hi</p>"
    assert body["textbody"] == "Hi"
    assert body["client_reference"] == "ref-1"


@override_settings(MAILERSEND_API_KEY="mk", **SENDER)
def test_mailersend_reads_message_id_header():
    with respx.mock:
        route = respx.post(MailerSender.API_URL).mock(
            return_value=httpx.Response(202, headers={"x-message-id": "ms-9"})
        )
        assert _send(MailerSender()) == "ms-9"

    request = route.calls.last.request
    assert request.headers["authorization"] == "Bearer mk"
    body = json.loads(request.content)
    assert body["to"] == [{"email": "ada@example.com"}]
    assert body["text"] == "Hi"


@override_settings(RESEND_API_KEY="rk", **SENDER)
def test_resend_sets_idempotency_key_and_from_header():
    with respx.mock:
        route = respx.post(ResendSender.API_URL).mock(
            return_value=httpx.Response(200, json={"id": "re-3"})
        )
        assert _send(ResendSender(), client_reference="log-7") == "re-3"

    request = route.calls.last.request
    assert request.headers["authorization"] == "Bearer rk"
    assert request.headers["idempotency-key"] == "log-7"
    body = json.loads(request.content)
    assert body["from"] == "Kora CX <hello@kora.test>"
    assert body["to"] == ["ada@example.com"]


@override_settings(RESEND_API_KEY="rk", **SENDER)
def test_resend_async_path():
    with respx.mock:
        respx.post(ResendSender.API_URL).mock(
            return_value=httpx.Response(200, json={"id": "re-async"})
        )
        message_id = asyncio.run(
            ResendSender().asend_email(
                subject="s",
                recipient_list=["ada@example.com"],
                html_content="<p>x</p>",
                text_content="x",
            )
        )

    assert message_id == "re-async"


@override_settings(RESEND_API_KEY="rk", **SENDER)
def test_http_provider_errors_raise_provider_error():
    with respx.mock:
        respx.post(ResendSender.API_URL).mock(return_value=httpx.Response(500))

        with pytest.raises(ProviderError):
            _send(ResendSender())

        respx.post(ResendSender.API_URL).mock(side_effect=httpx.ConnectTimeout("slow"))

        with pytest.raises(ProviderError):
            _send(ResendSender())


@override_settings(RESEND_API_KEY="rk", **SENDER)
def test_fail_silently_swallows_errors():
    with respx.mock:
        respx.post(ResendSender.API_URL).mock(return_value=httpx.Response(500))
        assert _send(ResendSender(), fail_silently=True) == ""


@pytest.mark.parametrize(
    ("sender", "setting"),
    [
        (ZeptoSender, "ZEPTO_API_KEY"),
        (MailerSender, "MAILERSEND_API_KEY"),
        (ResendSender, "RESEND_API_KEY"),
    ],
)
def test_http_providers_require_an_api_key(sender, setting):
    with override_settings(**{setting: ""}, **SENDER):
        with pytest.raises(ProviderNotConfiguredError):
            _send(sender())


@override_settings(EMAIL_PASSWORD="app-pass", **SENDER)
def test_gmail_sends_multipart_over_smtp_ssl():
    with mock.patch(
        "apps.notifications.messaging.email.handlers.smtp_sender.smtplib.SMTP_SSL"
    ) as smtp_class:
        smtp = smtp_class.return_value.__enter__.return_value
        message_id = _send(GmailSender(), reply_to_email="help@kora.test")

    smtp.login.assert_called_once_with("hello@kora.test", "app-pass")
    sent = smtp.send_message.call_args.args[0]
    assert sent["To"] == "ada@example.com"
    assert sent["Reply-To"] == "help@kora.test"
    assert sent.get_body(("html",)).get_content().strip() == "<p>Hi</p>"
    assert sent.get_body(("plain",)).get_content().strip() == "Hi"
    assert message_id == sent["Message-ID"]


@override_settings(EMAIL_PASSWORD="", **SENDER)
def test_gmail_requires_a_password():
    with pytest.raises(ProviderNotConfiguredError):
        _send(GmailSender())


@override_settings(**SENDER)
def test_console_sender_records_the_message():
    email_outbox.clear()
    message_id = _send(ConsoleEmailSender())
    assert message_id.startswith("console-")
    assert email_outbox[-1].recipient_list == ["ada@example.com"]
    assert email_outbox[-1].subject == "Your code"


@override_settings(**SENDER)
def test_send_email_renders_template_pairs():
    email_outbox.clear()

    ConsoleEmailSender().send_email(
        subject="Verify",
        recipient_list=["ada@example.com"],
        context={"first_name": "Ada", "code": "482913", "expires_minutes": 10},
        template_file_name="auth/verify_email",
    )

    message = email_outbox[-1]
    assert "482913" in message.html
    assert "482913" in message.text
    assert message.html.lstrip().lower().startswith("<!doctype html")


def test_sms_factory_auto_selects_configured_provider():
    with override_settings(SMS_PROVIDER="auto", TERMII_API_KEY="tk"):
        assert isinstance(SMSProviderFactory.get_sms_provider(), TermiiSMS)

    with override_settings(
        SMS_PROVIDER="auto",
        TERMII_API_KEY="",
        TWILIO_ACCOUNT_SID="AC1",
        TWILIO_AUTH_TOKEN="tok",
    ):
        assert isinstance(SMSProviderFactory.get_sms_provider(), TwilioSMS)

    with override_settings(
        SMS_PROVIDER="auto",
        TERMII_API_KEY="",
        TWILIO_ACCOUNT_SID="",
        TWILIO_AUTH_TOKEN="",
    ):
        assert isinstance(SMSProviderFactory.get_sms_provider(), ConsoleSMS)

    with pytest.raises(NotImplementedError):
        SMSProviderFactory.get_sms_provider("pager")


@override_settings(TERMII_API_KEY="tk", TERMII_SENDER="Kora")
def test_termii_posts_plain_sms():
    with respx.mock:
        route = respx.post(TermiiSMS.API_URL).mock(
            return_value=httpx.Response(200, json={"message_id": "tm-1"})
        )
        assert TermiiSMS().send_sms(to="+2348012345678", text="Code 123456") == "tm-1"

    body = json.loads(route.calls.last.request.content)
    assert body == {
        "api_key": "tk",
        "to": "+2348012345678",
        "from": "Kora",
        "sms": "Code 123456",
        "type": "plain",
        "channel": "generic",
    }


@override_settings(TERMII_API_KEY="tk")
def test_termii_rejection_is_retryable():
    with respx.mock:
        respx.post(TermiiSMS.API_URL).mock(return_value=httpx.Response(400))
        with pytest.raises(ProviderError):
            TermiiSMS().send_sms(to="+2348012345678", text="x")


def test_whatsapp_and_push_factories_fall_back_to_console():
    with override_settings(WHATSAPP_PROVIDER="auto", TWILIO_WHATSAPP_NUMBER=""):
        gateway = WhatsAppSenderFactory.get_whatsapp_provider()
        assert gateway.name == "console"

    with override_settings(PUSH_PROVIDER="auto", FCM_JSON_STR=""):
        assert isinstance(
            PushNotificationSenderFactory.get_push_provider(), ConsolePushHandler
        )

    with override_settings(PUSH_PROVIDER="auto", FCM_JSON_STR="{}"):
        assert isinstance(
            PushNotificationSenderFactory.get_push_provider(), FirebasePushHandler
        )


@override_settings(
    EMAIL_SMTP_HOST="smtp.relay.test",
    EMAIL_SMTP_PORT=0,
    EMAIL_SMTP_SECURITY="starttls",
    EMAIL_SMTP_USER="relay-user",
    EMAIL_SMTP_PASSWORD="relay-pass",
    **SENDER,
)
def test_smtp_sender_uses_starttls_on_the_configured_host():
    with mock.patch(
        "apps.notifications.messaging.email.handlers.smtp_sender.smtplib.SMTP"
    ) as smtp_class:
        smtp = smtp_class.return_value.__enter__.return_value
        _send(EmailSenderFactory.get_email_provider("smtp"))

    assert smtp_class.call_args.args[:2] == ("smtp.relay.test", 587)
    smtp.starttls.assert_called_once()
    smtp.login.assert_called_once_with("relay-user", "relay-pass")
    smtp.send_message.assert_called_once()


@override_settings(EMAIL_SMTP_HOST="", **SENDER)
def test_smtp_sender_requires_a_host():
    with pytest.raises(ProviderNotConfiguredError):
        _send(EmailSenderFactory.get_email_provider("smtp"))

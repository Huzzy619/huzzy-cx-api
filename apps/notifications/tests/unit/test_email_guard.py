"""Reserved test domains never reach a real provider; cancelled messages stay put."""

import asyncio
import json
from unittest import mock

import httpx
import pytest
import respx
from django.test import override_settings

from apps.notifications.messaging.email.guard import (
    SUPPRESSED_MESSAGE_ID,
    is_reserved_address,
)
from apps.notifications.messaging.email.handlers.console_sender import (
    ConsoleEmailSender,
)
from apps.notifications.messaging.email.handlers.console_sender import (
    outbox as email_outbox,
)
from apps.notifications.messaging.email.handlers.mailersend_sender import MailerSender
from apps.notifications.messaging.notifications.manager import deliver_now
from apps.notifications.models import MessageLog

pytestmark = pytest.mark.unit

GUARD_ON = dict(
    EMAIL_SUPPRESS_RESERVED_DOMAINS=True,
    MAILERSEND_API_KEY="mk",
    DEFAULT_FROM_EMAIL="hello@kora.test",
    DEFAULT_FROM_NAME="Kora CX",
)


@pytest.mark.parametrize(
    ("address", "reserved"),
    [
        ("cypress+123@example.com", True),
        ("ops@Mail.Example.ORG", True),
        ("a@example.net", True),
        ("seed@usability.kora.test", True),
        ("x@nowhere.invalid", True),
        ("x@box.example", True),
        ("dev@localhost", True),
        ("ada@kora.ng", False),
        ("ada@notexample.com", False),
        ("ada@example.com.ng", False),
        ("", False),
        ("not-an-email", False),
    ],
)
def test_reserved_address_classification(address, reserved):
    assert is_reserved_address(address) is reserved


def _send(sender, recipients):
    return sender.send_email(
        subject="Your code",
        recipient_list=recipients,
        html_content="<p>Hi</p>",
        text_content="Hi",
    )


@override_settings(**GUARD_ON)
def test_real_provider_is_not_called_for_reserved_recipients():
    with respx.mock:
        route = respx.post(MailerSender.API_URL).mock(return_value=httpx.Response(202))
        assert _send(MailerSender(), ["cypress+1@example.com"]) == SUPPRESSED_MESSAGE_ID
    assert not route.called


@override_settings(**GUARD_ON)
def test_async_path_is_guarded_too():
    with respx.mock:
        route = respx.post(MailerSender.API_URL).mock(return_value=httpx.Response(202))
        message_id = asyncio.run(
            MailerSender().asend_email(
                subject="s",
                recipient_list=["owner@example.com"],
                html_content="<p>x</p>",
                text_content="x",
            )
        )

    assert message_id == SUPPRESSED_MESSAGE_ID
    assert not route.called


@override_settings(**GUARD_ON)
def test_only_real_recipients_are_sent_when_mixed():
    with respx.mock:
        route = respx.post(MailerSender.API_URL).mock(
            return_value=httpx.Response(202, headers={"x-message-id": "ms-1"})
        )
        assert _send(MailerSender(), ["ada@kora.ng", "cypress@example.com"]) == "ms-1"

    body = json.loads(route.calls.last.request.content)
    assert body["to"] == [{"email": "ada@kora.ng"}]


@override_settings(**GUARD_ON)
def test_console_sender_still_records_reserved_recipients():
    email_outbox.clear()
    _send(ConsoleEmailSender(), ["cypress@example.com"])
    assert email_outbox[-1].recipient_list == ["cypress@example.com"]


@override_settings(**{**GUARD_ON, "EMAIL_SUPPRESS_RESERVED_DOMAINS": False})
def test_guard_can_be_switched_off():
    with respx.mock:
        route = respx.post(MailerSender.API_URL).mock(
            return_value=httpx.Response(202, headers={"x-message-id": "ms-2"})
        )
        assert _send(MailerSender(), ["cypress@example.com"]) == "ms-2"

    assert route.called


def _config():
    return {"template": "auth/login_otp", "subject": "Your code"}


@pytest.mark.django_db
@override_settings(**GUARD_ON)
def test_deliver_now_records_reserved_email_as_skipped_without_a_provider():
    log = MessageLog.objects.create(channel="email", recipient="cypress@example.com")

    with mock.patch(
        "apps.notifications.messaging.notifications.manager.build_observer"
    ) as build:
        result = deliver_now(
            log_id=str(log.id),
            channel="email",
            contact="cypress@example.com",
            config=_config(),
            data={},
        )

    build.assert_not_called()
    assert result.status == MessageLog.Status.SKIPPED
    assert result.provider == "test-domain"


@pytest.mark.django_db
@pytest.mark.parametrize(
    "status",
    [MessageLog.Status.SKIPPED, MessageLog.Status.FAILED, MessageLog.Status.SENT],
)
def test_a_pending_retry_does_not_resend_a_message_that_is_no_longer_queued(status):
    log = MessageLog.objects.create(
        channel="email", recipient="ada@kora.ng", status=status
    )

    with mock.patch(
        "apps.notifications.messaging.notifications.manager.build_observer"
    ) as build:
        result = deliver_now(
            log_id=str(log.id),
            channel="email",
            contact="ada@kora.ng",
            config=_config(),
            data={},
        )

    build.assert_not_called()
    assert result.status == status

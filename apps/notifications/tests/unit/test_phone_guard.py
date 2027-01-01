"""SMS and WhatsApp never reach fake numbers, or non-allowlisted ones in the sandbox."""

import asyncio

import httpx
import pytest
import respx
from django.test import override_settings

from apps.notifications.messaging.exceptions import RecipientSuppressed
from apps.notifications.messaging.notifications.manager import deliver_now
from apps.notifications.messaging.phone_guard import (
    REASON_SANDBOX,
    REASON_TEST_NUMBER,
    blocked_reason,
    is_fictional_number,
    normalize,
)
from apps.notifications.messaging.sms.handlers.console import ConsoleSMS
from apps.notifications.messaging.sms.handlers.console import outbox as sms_outbox
from apps.notifications.messaging.sms.handlers.termii import TermiiSMS
from apps.notifications.messaging.sms.handlers.twilio import TwilioSMS
from apps.notifications.messaging.whatsapp.handlers.twilio import TwilioWhatsAppSender
from apps.notifications.models import MessageLog

pytestmark = pytest.mark.unit

NG = "+2348031234567"
SANDBOX = dict(PHONE_SANDBOX=True, PHONE_SANDBOX_ALLOWLIST=[])
TERMII = dict(TERMII_API_KEY="tk", SMS_PROVIDER="termii")
TWILIO = dict(
    TWILIO_ACCOUNT_SID="AC1",
    TWILIO_AUTH_TOKEN="tt",
    TWILIO_FROM="+15005550006",
    TWILIO_WHATSAPP_NUMBER="+14155238886",
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("+234 803-123 4567", NG),
        ("2348031234567", NG),
        ("002348031234567", NG),
        ("whatsapp:+2348031234567", NG),
        ("(+234) 803 123 4567", NG),
        ("", ""),
        ("no digits", ""),
    ],
)
def test_normalize(raw, expected):
    assert normalize(raw) == expected


@pytest.mark.parametrize(
    ("number", "fictional"),
    [
        ("+12125550142", True),
        ("+1 (310) 555-0199", True),
        ("+447700900123", True),
        ("+442079460555", True),
        ("+441134960001", True),
        ("+12125550200", False),  # 555-0200 is outside the reserved block
        ("+447911123456", False),  # real UK mobile range
        (NG, False),
    ],
)
def test_fictional_ranges(number, fictional):
    assert is_fictional_number(number) is fictional


@override_settings(PHONE_SANDBOX=False)
def test_outside_the_sandbox_only_fictional_numbers_are_blocked():
    assert blocked_reason(NG) is None
    assert blocked_reason("+12125550142") == REASON_TEST_NUMBER


@override_settings(PHONE_SANDBOX=True, PHONE_SANDBOX_ALLOWLIST=["+234 803 123 4567"])
def test_sandbox_lets_only_allowlisted_numbers_through():
    assert blocked_reason("2348031234567") is None  # matched after normalising
    assert blocked_reason("+2348099990000") == REASON_SANDBOX
    assert blocked_reason("+12125550142") == REASON_TEST_NUMBER


@override_settings(
    PHONE_SANDBOX=True, PHONE_SANDBOX_ALLOWLIST="+2348031234567,+2348000000001"
)
def test_allowlist_accepts_a_comma_separated_string():
    assert blocked_reason("+2348000000001") is None


@override_settings(**SANDBOX, **TERMII)
def test_termii_is_not_called_for_a_sandboxed_number():
    with respx.mock:
        route = respx.post(TermiiSMS.API_URL).mock(return_value=httpx.Response(200))
        with pytest.raises(RecipientSuppressed) as exc:
            TermiiSMS().send_sms(to=NG, text="Code 123456")

    assert exc.value.reason == REASON_SANDBOX
    assert not route.called


@override_settings(PHONE_SANDBOX=True, PHONE_SANDBOX_ALLOWLIST=[NG], **TERMII)
def test_termii_sends_to_an_allowlisted_number():
    with respx.mock:
        route = respx.post(TermiiSMS.API_URL).mock(
            return_value=httpx.Response(200, json={"message_id": "tm-1"})
        )
        assert TermiiSMS().send_sms(to=NG, text="Code") == "tm-1"

    assert route.called


@override_settings(PHONE_SANDBOX=False, **TWILIO)
def test_twilio_sms_refuses_a_fictional_number_even_outside_the_sandbox():
    with respx.mock(assert_all_called=False) as router:
        route = router.route(host="api.twilio.com").mock(
            return_value=httpx.Response(201)
        )
        with pytest.raises(RecipientSuppressed) as exc:
            TwilioSMS().send_sms(to="+12125550142", text="x")

    assert exc.value.reason == REASON_TEST_NUMBER
    assert not route.called


@override_settings(**SANDBOX, **TWILIO)
def test_twilio_whatsapp_async_path_is_guarded():
    with respx.mock(assert_all_called=False) as router:
        route = router.route(host="api.twilio.com").mock(
            return_value=httpx.Response(201)
        )
        with pytest.raises(RecipientSuppressed):
            asyncio.run(TwilioWhatsAppSender().asend_message("hi", NG))

    assert not route.called


@override_settings(**SANDBOX)
def test_console_sms_is_never_guarded():
    sms_outbox.clear()
    ConsoleSMS().send_sms(to=NG, text="Code")
    assert sms_outbox[-1] == (NG, "Code")


@pytest.mark.django_db
@override_settings(**SANDBOX, **TERMII)
def test_deliver_now_records_a_sandboxed_sms_as_skipped_and_never_retries():
    log = MessageLog.objects.create(channel="sms", recipient=NG)

    with respx.mock:
        route = respx.post(TermiiSMS.API_URL).mock(return_value=httpx.Response(200))
        result = deliver_now(
            log_id=str(log.id),
            channel="sms",
            contact=NG,
            config={"message": "Your code is {{ code }}"},
            data={"code": "123456"},
        )

    assert not route.called
    assert result.status == MessageLog.Status.SKIPPED
    assert result.provider == REASON_SANDBOX


@pytest.mark.django_db
@override_settings(**SANDBOX)
def test_deliver_now_with_console_sms_still_sends_in_the_sandbox():
    log = MessageLog.objects.create(channel="sms", recipient=NG)

    with override_settings(SMS_PROVIDER="console"):
        result = deliver_now(
            log_id=str(log.id),
            channel="sms",
            contact=NG,
            config={"message": "Your code is {{ code }}"},
            data={"code": "123456"},
        )

    assert result.status == MessageLog.Status.SENT
    assert result.provider == "console"

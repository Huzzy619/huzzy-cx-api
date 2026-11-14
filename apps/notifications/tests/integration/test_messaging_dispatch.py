"""send_notification: preferences, bypass, dedupe and delivery logging."""

from __future__ import annotations

from unittest import mock

import pytest
from django.test import override_settings

from apps.notifications.messaging.email.handlers.console_sender import (
    outbox as email_outbox,
)
from apps.notifications.messaging.enums import NotificationChannel
from apps.notifications.messaging.exceptions import ProviderError
from apps.notifications.messaging.notifications.manager import send_notification
from apps.notifications.messaging.notifications.schema import EmailConfig, SMSConfig
from apps.notifications.messaging.sms.handlers.console import outbox as sms_outbox
from apps.notifications.models import MessageLog, NotificationPreference
from testkit import factories

pytestmark = pytest.mark.integration

CONSOLE = dict(EMAIL_PROVIDER="console", SMS_PROVIDER="console")
EMAIL = EmailConfig(template="auth/login_otp", subject="Your sign-in code")
DATA = {"first_name": "Ada", "code": "730154", "expires_minutes": 10}


@pytest.fixture(autouse=True)
def _clear_outboxes():
    email_outbox.clear()
    sms_outbox.clear()


async def _opt_out(user, organisation, **flags):
    await NotificationPreference.objects.acreate(
        user=user, organisation=organisation, **flags
    )


@override_settings(**CONSOLE)
async def test_email_is_rendered_sent_and_logged(db):
    user = await factories.UserFactory.create()
    [log] = await send_notification(
        user_id=user.id, contact=user.email, data=DATA, email_config=EMAIL
    )
    await log.arefresh_from_db()
    assert log.status == MessageLog.Status.SENT
    assert log.provider == "console"
    assert log.template == "auth/login_otp"
    assert log.provider_message_id.startswith("console-")
    assert email_outbox[-1].recipient_list == [user.email]
    assert "730154" in email_outbox[-1].html


@override_settings(**CONSOLE)
async def test_opted_out_channel_is_skipped(db, organisation):
    user = await factories.UserFactory.create()
    await _opt_out(user, organisation, email_opt_out=True)
    [log] = await send_notification(
        user_id=user.id,
        contact=user.email,
        data=DATA,
        email_config=EMAIL,
        organisation_id=organisation.id,
    )
    assert log.status == MessageLog.Status.SKIPPED
    assert log.provider == "opt-out"
    assert not email_outbox


@override_settings(**CONSOLE)
async def test_security_messages_bypass_opt_out(db, organisation):
    user = await factories.UserFactory.create(phone_number="+2348012345678")
    await _opt_out(user, organisation, email_opt_out=True, sms_opt_out=True)
    logs = await send_notification(
        user_id=user.id,
        contact=user.phone_number,
        data=DATA,
        channels={NotificationChannel.SMS},
        sms_config=SMSConfig(template="login_otp"),
        bypass_preferences=True,
        organisation_id=organisation.id,
    )
    assert [log.status for log in logs] == [MessageLog.Status.QUEUED]
    await logs[0].arefresh_from_db()
    assert logs[0].status == MessageLog.Status.SENT
    assert sms_outbox[-1][0] == "+2348012345678"
    assert "730154" in sms_outbox[-1][1]


@override_settings(**CONSOLE)
async def test_missing_contact_is_skipped(db):
    user = await factories.UserFactory.create()
    [log] = await send_notification(
        user_id=user.id, contact="", data=DATA, email_config=EMAIL
    )
    assert log.status == MessageLog.Status.SKIPPED
    assert log.provider == "no-contact"


@override_settings(**CONSOLE)
async def test_dedupe_key_sends_once(db):
    user = await factories.UserFactory.create()
    first = await send_notification(
        user_id=user.id,
        contact=user.email,
        data=DATA,
        email_config=EMAIL,
        dedupe_key="k1",
    )
    second = await send_notification(
        user_id=user.id,
        contact=user.email,
        data=DATA,
        email_config=EMAIL,
        dedupe_key="k1",
    )
    assert first[0].id == second[0].id
    assert len(email_outbox) == 1
    assert await MessageLog.objects.filter(dedupe_key="k1").acount() == 1


async def test_channel_without_config_is_rejected(db):
    with pytest.raises(ValueError):
        await send_notification(
            user_id=None,
            contact="+2348012345678",
            data=DATA,
            channels={NotificationChannel.SMS},
        )


@override_settings(**CONSOLE)
async def test_provider_failure_marks_the_log_failed(db):
    user = await factories.UserFactory.create()
    with mock.patch(
        "apps.notifications.messaging.email.handlers.console_sender."
        "ConsoleEmailSender.deliver",
        side_effect=ProviderError("boom"),
    ):
        [log] = await send_notification(
            user_id=user.id, contact=user.email, data=DATA, email_config=EMAIL
        )
    await log.arefresh_from_db()
    assert log.status == MessageLog.Status.FAILED
    assert "boom" in log.error
    assert log.attempts == 1


@override_settings(EMAIL_PROVIDER="resend", RESEND_API_KEY="")
async def test_unconfigured_provider_fails_without_retry(db):
    user = await factories.UserFactory.create()
    [log] = await send_notification(
        user_id=user.id, contact=user.email, data=DATA, email_config=EMAIL
    )
    await log.arefresh_from_db()
    assert log.status == MessageLog.Status.FAILED
    assert "RESEND_API_KEY" in log.error


@override_settings(**CONSOLE)
async def test_log_never_stores_the_code(db):
    user = await factories.UserFactory.create()
    [log] = await send_notification(
        user_id=user.id, contact=user.email, data=DATA, email_config=EMAIL
    )
    await log.arefresh_from_db()
    stored = " ".join(
        str(getattr(log, field.attname)) for field in MessageLog._meta.concrete_fields
    )
    assert "730154" not in stored

"""S09: desk toast, offline cascade, debounce, and the jobs flag."""

import uuid
from pathlib import Path
from unittest.mock import patch

import pytest
from asgiref.sync import sync_to_async
from django.test import override_settings
from temporalio.common import ActivityIDConflictPolicy, ActivityIDReusePolicy
from temporalio.exceptions import ActivityAlreadyStartedError

from apps.agents.consumers_workspace import WorkspaceConsumer
from apps.common.outbox import OutboxEvent
from apps.identity.models import OrganisationMembership
from apps.notifications.messaging.email.handlers.console_sender import (
    outbox as email_outbox,
)
from apps.notifications.messaging.sms.handlers.console import outbox as sms_outbox
from apps.notifications.models import NotificationDispatch, NotificationInboxItem
from apps.notifications.services.delivery.dispatch import deliver_notification
from apps.notifications.services.delivery.starter import start_notification_dispatch
from apps.notifications.services.rules.seed import seed_default_rules
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient
from testkit.tokens import aissue_hs256_token
from testkit.ws import open_socket
from workers.outbox_tasks import handle_domain_event

pytestmark = pytest.mark.integration

SECRET = "s09-notifications-secret-key-32b"
AUTH = dict(
    AUTH_JWT_SECRET=SECRET,
    AUTH_TOKEN_SECRET=SECRET,
    AUTH_JWT_ALGORITHM="HS256",
)
PAN = "1234567890123456"


def _supervisor(organisation):
    user = factories.UserFactory(phone_number="+2348012345678")
    factories.MembershipFactory(
        organisation=organisation,
        user=user,
        role=OrganisationMembership.Role.SUPERVISOR,
    )

    rule = seed_default_rules(organisation)
    rule.body_template = f"Account {PAN} overflowed."
    rule.save(update_fields=["body_template"])

    return user, rule


async def _asupervisor(organisation):
    user = await factories.UserFactory.create(phone_number="+2348012345678")
    await factories.MembershipFactory.create(
        organisation=organisation,
        user=user,
        role=OrganisationMembership.Role.SUPERVISOR,
    )

    rule = await sync_to_async(seed_default_rules)(organisation)
    rule.body_template = f"Account {PAN} overflowed."
    await rule.asave(update_fields=["body_template"])

    return user, rule


def _envelope(organisation, aggregate_id) -> dict:
    return {
        "event_id": str(uuid.uuid4()),
        "event_type": "interaction.overflow",
        "aggregate_id": str(aggregate_id),
        "organisation_id": str(organisation.id),
        "correlation_id": str(uuid.uuid4()),
        "payload": {},
    }


@override_settings(**AUTH)
@pytest.mark.django_db(transaction=True)
async def test_online_user_gets_a_toast_and_no_sms(db, organisation):
    user, _rule = await _asupervisor(organisation)
    token = await aissue_hs256_token(
        subject=str(user.id),
        organisation_id=str(organisation.id),
        secret=SECRET,
    )

    envelope = _envelope(organisation, uuid.uuid4())

    desk = await open_socket(WorkspaceConsumer.as_asgi(), "/ws/v1/workspace", token)
    await desk.receive_json_from()
    await sync_to_async(handle_domain_event)(envelope)
    frame = await desk.receive_json_from()
    assert frame["type"] == "notification.toast"
    assert frame["payload"]["title"]
    assert PAN not in frame["payload"]["body"]
    assert "inbox_id" in frame["payload"]
    await desk.disconnect()

    assert await NotificationInboxItem.objects.filter(user=user).acount() == 1
    assert await NotificationDispatch.objects.acount() == 0


def test_offline_urgent_rule_requests_sms_and_email(db, organisation):
    user, _rule = _supervisor(organisation)
    envelope = _envelope(organisation, uuid.uuid4())
    handle_domain_event(envelope)
    requested = OutboxEvent.objects.filter(
        organisation=organisation,
        event_type="notification.dispatch_requested",
    )
    assert requested.count() == 1
    sms_outbox.clear()
    email_outbox.clear()
    handle_domain_event(requested.get().envelope())
    assert len(sms_outbox) == 1
    assert len(email_outbox) == 1
    bodies = [text for _to, text in sms_outbox]
    bodies += [message.text + message.html for message in email_outbox]
    assert all(PAN not in body for body in bodies)

    statuses = set(
        NotificationDispatch.objects.filter(inbox_item__user=user).values_list(
            "channel", "status"
        )
    )

    assert statuses == {
        (NotificationDispatch.Channel.SMS, NotificationDispatch.Status.SENT),
        (NotificationDispatch.Channel.EMAIL, NotificationDispatch.Status.SENT),
        # Push is always attempted; no phone is registered here (M04).
        (NotificationDispatch.Channel.PUSH, NotificationDispatch.Status.SKIPPED),
    }


def test_identical_alerts_collapse_to_one_inbox_row(db, organisation):
    user, rule = _supervisor(organisation)
    rule.debounce_seconds = 60
    rule.save(update_fields=["debounce_seconds"])
    aggregate_id = uuid.uuid4()
    for _ in range(50):
        handle_domain_event(_envelope(organisation, aggregate_id))

    assert NotificationInboxItem.objects.filter(user=user).count() == 1


async def test_second_dispatch_does_not_call_the_provider_again(db, organisation):
    user, _rule = await _asupervisor(organisation)
    await sync_to_async(handle_domain_event)(_envelope(organisation, uuid.uuid4()))
    item = await NotificationInboxItem.objects.aget(user=user)
    sms_outbox.clear()
    email_outbox.clear()
    await deliver_notification(inbox_item_id=item.id, organisation_id=organisation.id)
    await deliver_notification(inbox_item_id=item.id, organisation_id=organisation.id)
    assert len(sms_outbox) + len(email_outbox) == 2


@override_settings(TEMPORAL_JOBS_NOTIFY="celery")
async def test_celery_flag_does_not_open_a_temporal_client(db, organisation):
    with (
        patch("workers.notification_tasks.dispatch_notification.delay") as delay,
        patch("temporalio.client.Client") as client,
    ):
        result = await start_notification_dispatch(
            inbox_item_id=uuid.uuid4(),
            organisation_id=organisation.id,
        )

    assert result == "celery"
    delay.assert_called_once()
    client.connect.assert_not_called()


@override_settings(TEMPORAL_JOBS_NOTIFY="temporal")
async def test_temporal_flag_starts_one_activity(db, organisation):
    inbox_id = uuid.uuid4()
    calls: list[dict] = []

    class _Handle:
        async def start_activity(self, activity, **kwargs):  # noqa: ARG002
            if calls:
                raise ActivityAlreadyStartedError(kwargs["id"], activity)
            calls.append(kwargs)

    class _Client:
        @staticmethod
        async def connect(*_args, **_kwargs):
            return _Handle()

    with patch("temporalio.client.Client", _Client):
        first = await start_notification_dispatch(
            inbox_item_id=inbox_id,
            organisation_id=organisation.id,
        )
        second = await start_notification_dispatch(
            inbox_item_id=inbox_id,
            organisation_id=organisation.id,
        )

    assert first == "started"
    assert second == "exists"
    assert calls[0]["id"] == f"notify:{inbox_id}"
    assert calls[0]["task_queue"] == "kora.jobs"
    assert calls[0]["id_conflict_policy"] == ActivityIDConflictPolicy.USE_EXISTING
    assert calls[0]["id_reuse_policy"] == ActivityIDReusePolicy.REJECT_DUPLICATE


@override_settings(**AUTH)
async def test_other_organisation_cannot_read_the_inbox(db, organisation):
    user, _rule = await _asupervisor(organisation)
    await sync_to_async(handle_domain_event)(_envelope(organisation, uuid.uuid4()))
    item = await NotificationInboxItem.objects.aget(user=user)
    other = await factories.OrganisationFactory.create()
    outsider = await factories.MembershipFactory.create(organisation=other)
    token = await aissue_hs256_token(
        subject=str(outsider.user_id),
        organisation_id=str(other.id),
        secret=SECRET,
    )

    client = AuthenticatedTestAsyncClient()
    listed = await client.get(f"/api/v1/{other.id}/notifications", token=token)
    assert listed.status_code == 200
    assert listed.json()["items"] == []
    marked = await client.post(
        f"/api/v1/{other.id}/notifications/{item.id}/read", token=token
    )
    assert marked.status_code == 404

    own = await aissue_hs256_token(
        subject=str(user.id),
        organisation_id=str(organisation.id),
        secret=SECRET,
    )

    saved = await client.put(
        f"/api/v1/{organisation.id}/notifications/preferences",
        json={"sms_opt_out": True, "quiet_start": "22:00", "quiet_end": "06:00"},
        token=own,
    )

    assert saved.status_code == 200
    assert saved.json()["sms_opt_out"] is True
    listed_own = await client.get(f"/api/v1/{organisation.id}/notifications", token=own)
    assert [row["id"] for row in listed_own.json()["items"]] == [str(item.id)]
    read = await client.post(
        f"/api/v1/{organisation.id}/notifications/{item.id}/read", token=own
    )
    assert read.status_code == 200
    assert read.json()["read_at"] is not None


def test_voice_worker_has_no_temporal_import():
    root = Path(__file__).resolve().parents[4] / "voice_worker"
    files = [path for path in root.rglob("*.py") if ".venv" not in path.parts]
    files.append(root / "pyproject.toml")

    for path in files:
        assert "temporalio" not in path.read_text(encoding="utf-8")
        assert "temporalio" not in path.read_text(encoding="utf-8")
        assert "temporalio" not in path.read_text(encoding="utf-8")

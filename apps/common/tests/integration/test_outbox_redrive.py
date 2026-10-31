"""Outbox publish/ack/redrive and dead-lettering behaviour."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from django.test import override_settings
from django.utils import timezone

from apps.common.outbox import (
    OutboxEvent,
    outbox_backoff_seconds,
    write_outbox_event,
)
from workers.outbox_tasks import (
    ack_outbox_delivered,
    publish_outbox_events,
    redrive_failed_outbox_events,
)

pytestmark = pytest.mark.integration


def _write_event(db, organisation, **overrides):
    import uuid

    kwargs = dict(
        organisation=organisation,
        aggregate_type="interactions.interaction",
        aggregate_id=uuid.uuid4(),
        event_type="interaction.completed",
    )
    kwargs.update(overrides)
    return write_outbox_event(**kwargs)


def test_publish_ack_and_redrive_failed(db, organisation):
    event = _write_event(db, organisation)

    with patch("config.celery.app.send_task") as send:
        send.return_value = None
        assert publish_outbox_events() == 1

    event.refresh_from_db()
    assert event.status == OutboxEvent.Status.PUBLISHED

    ack_outbox_delivered(str(event.id))
    event.refresh_from_db()
    assert event.status == OutboxEvent.Status.DELIVERED


def test_failed_send_goes_to_failed_with_backoff(db, organisation):
    event = _write_event(db, organisation)

    with patch(
        "config.celery.app.send_task", side_effect=RuntimeError("broker down")
    ):
        assert publish_outbox_events() == 0

    event.refresh_from_db()
    assert event.status == OutboxEvent.Status.FAILED
    assert event.attempts == 1
    assert event.last_error.startswith("RuntimeError")
    expected = timezone.now() + timezone.timedelta(
        seconds=outbox_backoff_seconds(1)
    )
    assert abs((event.next_retry_at - expected).total_seconds()) < 2


def test_redrive_returns_failed_to_pending(db, organisation):
    event = _write_event(db, organisation)
    event.status = OutboxEvent.Status.FAILED
    event.next_retry_at = timezone.now() - timezone.timedelta(seconds=10)
    event.save(update_fields=["status", "next_retry_at"])

    assert redrive_failed_outbox_events() == 1
    event.refresh_from_db()
    assert event.status == OutboxEvent.Status.PENDING
    assert event.next_retry_at is None


def test_redrive_skips_future_backoff(db, organisation):
    event = _write_event(db, organisation)
    event.status = OutboxEvent.Status.FAILED
    event.next_retry_at = timezone.now() + timezone.timedelta(minutes=30)
    event.save(update_fields=["status", "next_retry_at"])

    assert redrive_failed_outbox_events() == 0


@override_settings(OUTBOX_MAX_ATTEMPTS=2)
def test_exhausted_attempts_become_dead(db, organisation):
    event = _write_event(db, organisation)

    with patch(
        "config.celery.app.send_task",
        side_effect=RuntimeError("broker down"),
    ):
        assert publish_outbox_events() == 0
        event.refresh_from_db()
        assert event.status == OutboxEvent.Status.FAILED
        assert event.attempts == 1

        event.next_retry_at = timezone.now() - timezone.timedelta(seconds=1)
        event.save(update_fields=["next_retry_at"])
        redrive_failed_outbox_events()
        assert publish_outbox_events() == 0

    event.refresh_from_db()
    assert event.status == OutboxEvent.Status.DEAD
    assert event.attempts == 2


def test_backoff_is_exponential_and_capped():
    assert outbox_backoff_seconds(1) == 1
    assert outbox_backoff_seconds(2) == 2
    assert outbox_backoff_seconds(3) == 4
    assert outbox_backoff_seconds(12) == 300
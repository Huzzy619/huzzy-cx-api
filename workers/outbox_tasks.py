"""Outbox publisher and redrive.

Claims unpublished outbox rows and hands them to the broker. Consumers process
events idempotently: delivery is at-least-once. Lifecycle:

``PENDING`` -> ``PUBLISHED`` (accepted by the broker) -> ``DELIVERED`` (acked
by the consumer). Failed sends move to ``FAILED`` with exponential backoff and
are re-driven by ``redrive_failed_outbox_events``; rows that exhaust retries are
marked ``DEAD`` and surfaced through the alert hook. ``PUBLISHED`` rows that are
never acked within the delivery tolerance are republished so storms cannot
silently swallow events.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from celery import shared_task
from django.db import models, transaction
from django.utils import timezone

from apps.common.outbox import OutboxEvent, outbox_backoff_seconds, outbox_max_attempts

logger = logging.getLogger(__name__)

_outbox_alerter: Callable[[dict[str, Any]], None] | None = None


def set_outbox_alerter(alerter: Callable[[dict[str, Any]], None] | None) -> None:
    """Register an external alert sink (email, webhook, Slack...)."""

    global _outbox_alerter
    _outbox_alerter = alerter


def _alert(**details: Any) -> None:
    message = f"Outbox event {details.get('event_id')} {details.get('message')}"
    logger.error(message)
    if _outbox_alerter is not None:
        _outbox_alerter(details)


@shared_task
def publish_outbox_events(batch_size: int = 100) -> int:
    published = 0
    now = timezone.now()
    oldest_pending = (
        OutboxEvent.objects.filter(
            status=OutboxEvent.Status.PENDING,
            published_at__isnull=True,
        )
        .order_by("created_at")
        .values_list("created_at", flat=True)
        .first()
    )
    if oldest_pending is not None:
        lag_seconds = (now - oldest_pending).total_seconds()
        logger.info("outbox lag unpublished_age_seconds=%.3f", lag_seconds)
    candidate_ids = list(
        OutboxEvent.objects.filter(
            status__in=[
                OutboxEvent.Status.PENDING,
                OutboxEvent.Status.PUBLISHED,
            ]
        )
        .filter(
            models.Q(
                status=OutboxEvent.Status.PENDING,
                next_retry_at__isnull=True,
            )
            | models.Q(
                status=OutboxEvent.Status.PENDING,
                next_retry_at__lte=now,
            )
            | models.Q(
                status=OutboxEvent.Status.PUBLISHED,
                published_at__lte=now - timezone.timedelta(minutes=15),
            )
        )
        .order_by("created_at")
        .values_list("id", flat=True)[:batch_size]
    )
    for event_id in candidate_ids:
        with transaction.atomic():
            event = (
                OutboxEvent.objects.select_for_update(skip_locked=True)
                .filter(
                    pk=event_id,
                    status__in=[
                        OutboxEvent.Status.PENDING,
                        OutboxEvent.Status.PUBLISHED,
                    ],
                )
                .first()
            )
            if event is None:
                continue
            envelope = event.envelope()
            try:
                from config.celery import app

                app.send_task(
                    "workers.outbox_tasks.handle_domain_event",
                    args=[envelope],
                    queue="default",
                )
            except Exception as exc:  # noqa: BLE001
                event.attempts += 1
                event.last_error = f"{type(exc).__name__}: {exc}"[:2000]
                if event.attempts >= outbox_max_attempts():
                    event.status = OutboxEvent.Status.DEAD
                    event.next_retry_at = None
                    _alert(
                        event_id=str(event.id),
                        event_type=event.event_type,
                        message=f"moved to dead after {event.attempts} attempts",
                    )
                else:
                    event.status = OutboxEvent.Status.FAILED
                    event.next_retry_at = timezone.now() + timezone.timedelta(
                        seconds=outbox_backoff_seconds(event.attempts)
                    )
                event.save(
                    update_fields=[
                        "attempts",
                        "last_error",
                        "status",
                        "next_retry_at",
                    ]
                )
                continue
            event.status = OutboxEvent.Status.PUBLISHED
            event.attempts += 1
            event.published_at = timezone.now()
            event.next_retry_at = None
            event.save(
                update_fields=[
                    "status",
                    "attempts",
                    "published_at",
                    "next_retry_at",
                ]
            )
            published += 1
    return published


@shared_task
def redrive_failed_outbox_events(batch_size: int = 200) -> int:
    """Return retryable FAILED rows to PENDING for the next publisher pass."""

    now = timezone.now()
    updated = OutboxEvent.objects.filter(
        status=OutboxEvent.Status.FAILED,
        next_retry_at__isnull=False,
        next_retry_at__lte=now,
    ).update(
        status=OutboxEvent.Status.PENDING,
        next_retry_at=None,
    )
    if updated:
        logger.info("Redrived %d failed outbox events", updated)
    return updated


@shared_task
def ack_outbox_delivered(event_id: str) -> None:
    """Consumer acknowledgement: dispatched event was processed."""

    OutboxEvent.objects.filter(
        pk=event_id, status=OutboxEvent.Status.PUBLISHED
    ).update(status=OutboxEvent.Status.DELIVERED)


@shared_task
def handle_domain_event(envelope: dict) -> None:
    """Route a published domain event to its handler.

    Handlers must be idempotent. Delivery is acknowledged afterwards so the
    publisher can distinguish ack'ed work from stale, republishable messages.
    """

    handlers = {
        "interaction.answered": _on_interaction_answered,
        "interaction.ended": _on_interaction_ended,
        "interaction.failed": _on_interaction_failed,
        "interaction.completed": _on_interaction_completed,
    }
    handler = handlers.get(envelope.get("event_type", ""))
    if handler is not None:
        handler(envelope)
    ack_outbox_delivered.delay(envelope["event_id"])


def _on_interaction_answered(envelope: dict) -> None:
    from workers.campaign_tasks import reconcile_dial_attempts

    reconcile_dial_attempts.delay(
        envelope["aggregate_id"], "interaction.answered"
    )


def _on_interaction_ended(envelope: dict) -> None:
    from workers.campaign_tasks import reconcile_dial_attempts
    from workers.interaction_tasks import process_ended_interaction

    reconcile_dial_attempts.delay(
        envelope["aggregate_id"], "interaction.ended"
    )
    process_ended_interaction.delay(envelope["aggregate_id"])


def _on_interaction_failed(envelope: dict) -> None:
    from workers.campaign_tasks import reconcile_dial_attempts

    reconcile_dial_attempts.delay(
        envelope["aggregate_id"], "interaction.failed"
    )


def _on_interaction_completed(envelope: dict) -> None:
    from workers.ai_tasks import generate_interaction_summary

    generate_interaction_summary.delay(envelope["aggregate_id"])
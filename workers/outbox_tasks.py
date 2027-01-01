"""Outbox publisher and redrive.

Claims unpublished outbox rows and hands them to the broker. Consumers process
events idempotently: delivery is at-least-once. Lifecycle:

``PENDING`` -> ``PUBLISHED`` (accepted by the broker) -> ``DELIVERED`` (acked
by the consumer). Failed sends move to ``FAILED`` with exponential backoff and
are re-driven by ``redrive_failed_outbox_events``; rows that exhaust retries are
marked ``DEAD`` and logged. ``PUBLISHED`` rows that are
never acked within the delivery tolerance are republished so storms cannot
silently swallow events.
"""

import logging
from typing import Any

from asgiref.sync import async_to_sync
from django.db import models, transaction
from django.utils import timezone

from apps.common.outbox import OutboxEvent, outbox_backoff_seconds, outbox_max_attempts
from apps.common.tasks import shared_task
from apps.developer.ports import SvixNotConfiguredError

logger = logging.getLogger(__name__)


def _alert(**details: Any) -> None:
    message = f"Outbox event {details.get('event_id')} {details.get('message')}"
    logger.error(message)


@shared_task
def publish_outbox_events(batch_size: int = 100) -> int:
    """Send waiting outbox events to the workers.

    Each row is locked with ``skip_locked``, so several publishers can run
    together. Events are delivered at least once, so handlers must cope with
    repeats. A row that keeps failing is marked dead and raises an alert.
    """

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

    OutboxEvent.objects.filter(pk=event_id, status=OutboxEvent.Status.PUBLISHED).update(
        status=OutboxEvent.Status.DELIVERED
    )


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
        "interaction.wrap_up": _on_interaction_wrap_up,
        "interaction.completed": _on_interaction_completed,
        # Closed by the workflow (expired, identity not verified) or a person (M10).
        "high_risk_action.rejected": _on_approval_closed,
        "assistant_plan.approved": _on_assistant_plan_approved,
    }

    event_type = envelope.get("event_type", "")
    _enqueue_webhook_dispatch(envelope)

    if event_type == "billing.seats_changed":
        _on_billing_seats_changed(envelope)
    elif event_type == "billing.usage_recorded":
        _on_billing_usage_recorded(envelope)
    elif event_type == "notification.dispatch_requested":
        _on_notification_dispatch(envelope)
    elif event_type == "high_risk_action.submitted":
        _on_high_risk_submitted(envelope)
    elif event_type == "high_risk_action.pending_approval":
        # Approvers get their inbox item and push from the approvals notifier,
        # which also applies the org's rules for this event (M10).
        _on_approval_pending(envelope)
        _on_workflow_triggers(envelope)
    elif event_type == "workflow_run.requested":
        _on_workflow_run_requested(envelope)
    elif event_type == "message.received":
        _on_message_received(envelope)
    elif _is_messaging_event(event_type):
        _on_messaging_event(envelope)
    else:
        handler = handlers.get(event_type)
        if handler is not None:
            handler(envelope)

        from apps.notifications.services.rules.router import route_notification

        async_to_sync(route_notification)(envelope)
        _on_workflow_triggers(envelope)

    ack_outbox_delivered.delay(envelope["event_id"])


def _enqueue_webhook_dispatch(envelope: dict) -> None:
    """Fan a public-catalog event out to Svix (customer webhooks)."""

    from apps.developer.catalog import public_event_type

    if public_event_type(str(envelope.get("event_type") or "")) is None:
        return

    payload = envelope.get("payload") or {}
    if payload.get("simulation") or payload.get("cloud_grading"):
        return

    # Simulation / Cloud grading traffic must not hit customer endpoints.
    if str(envelope.get("aggregate_type") or "") == "interaction":
        from apps.interactions.models import Interaction

        interaction = Interaction.objects.filter(
            id=envelope.get("aggregate_id")
        ).first()
        if interaction is not None and interaction.is_simulation:
            return

    svix_dispatch_message.delay(envelope)


@shared_task(
    bind=True,
    autoretry_for=(Exception,),
    dont_autoretry_for=(SvixNotConfiguredError,),
    retry_backoff=True,
    retry_backoff_max=600,
    retry_jitter=True,
    max_retries=8,
)
def svix_dispatch_message(self, envelope: dict) -> str | None:
    """Send one outbox event to Svix with ``Idempotency-Key = event_id``.

    Retries apply only to Svix failures; an unconfigured Svix is a no-op so
    local stacks without a token keep working.
    """

    from apps.developer.providers import get_webhook_provider
    from apps.developer.services.dispatch import dispatch_envelope

    try:
        provider = get_webhook_provider()
    except SvixNotConfiguredError:
        logger.debug("svix not configured; skipping %s", envelope.get("event_id"))
        return None

    audit = dispatch_envelope(envelope, provider=provider)
    return audit.svix_msg_id if audit is not None else None


def _on_interaction_answered(envelope: dict) -> None:
    from workers.campaign_tasks import reconcile_dial_attempts

    reconcile_dial_attempts.delay(envelope["aggregate_id"], "interaction.answered")


def _on_interaction_ended(envelope: dict) -> None:
    from workers.campaign_tasks import reconcile_dial_attempts
    from workers.interaction_tasks import process_ended_interaction

    reconcile_dial_attempts.delay(envelope["aggregate_id"], "interaction.ended")
    process_ended_interaction.delay(envelope["aggregate_id"])


def _on_interaction_failed(envelope: dict) -> None:
    from workers.campaign_tasks import reconcile_dial_attempts

    reconcile_dial_attempts.delay(envelope["aggregate_id"], "interaction.failed")


def _celery_summary_enabled() -> bool:
    from django.conf import settings

    mode = str(getattr(settings, "TEMPORAL_POSTCALL", "off") or "off")
    return mode in {"off", "celery", "dual"}


# A transcript of what people said arrives a few seconds after they hang up.
POSTCALL_WAIT_SECONDS = 5


def _awaiting_human_transcript(interaction_id) -> bool:
    from apps.interactions.models import Interaction
    from apps.interactions.services.transcripts.human_transcript import (
        awaiting_human_transcript,
    )

    interaction = Interaction.objects.filter(pk=interaction_id).first()

    return interaction is not None and async_to_sync(awaiting_human_transcript)(
        interaction
    )


@shared_task(
    autoretry_for=(Exception,), retry_backoff=True, retry_jitter=True, max_retries=5
)
def start_postcall_when_ready(envelope: dict) -> None:
    _start_postcall(envelope)


def _is_demo_call(interaction_id) -> bool:
    from apps.interactions.models import Interaction
    from apps.public_demo.origin import is_demo_call

    interaction = Interaction.objects.filter(pk=interaction_id).first()

    return interaction is not None and is_demo_call(interaction)


def _start_postcall(envelope: dict) -> None:
    from apps.interactions.services.postcall.starter import start_postcall_workflow

    if _is_demo_call(envelope["aggregate_id"]):
        return  # a visitor on the home page: no summary, grade or follow-up

    if _awaiting_human_transcript(envelope["aggregate_id"]):
        start_postcall_when_ready.apply_async(
            args=[envelope], countdown=POSTCALL_WAIT_SECONDS
        )
        return

    async_to_sync(start_postcall_workflow)(
        interaction_id=envelope["aggregate_id"],
        organisation_id=envelope.get("organisation_id"),
        correlation_id=str(envelope.get("correlation_id") or ""),
    )


def _on_interaction_wrap_up(envelope: dict) -> None:
    _start_postcall(envelope)


def _on_interaction_completed(envelope: dict) -> None:
    from workers.campaign_tasks import reconcile_dial_attempts

    reconcile_dial_attempts.delay(envelope["aggregate_id"], "interaction.completed")

    if _celery_summary_enabled():
        from workers.ai_tasks import generate_interaction_summary

        generate_interaction_summary.delay(envelope["aggregate_id"])

    _start_postcall(envelope)


def _on_notification_dispatch(envelope: dict) -> None:
    from apps.notifications.services.delivery.starter import start_notification_dispatch

    async_to_sync(start_notification_dispatch)(
        inbox_item_id=envelope["aggregate_id"],
        organisation_id=envelope.get("organisation_id"),
    )


def _on_high_risk_submitted(envelope: dict) -> None:
    from apps.actions.services.starter import start_hra_workflow

    async_to_sync(start_hra_workflow)(
        request_id=envelope["aggregate_id"],
        organisation_id=envelope.get("organisation_id"),
        correlation_id=str(envelope.get("correlation_id") or ""),
    )


def _on_assistant_plan_approved(envelope: dict) -> None:
    from apps.assistant.plans.starter import start_plan

    async_to_sync(start_plan)(
        plan_id=envelope["aggregate_id"],
        organisation_id=envelope.get("organisation_id"),
    )


def _on_approval_pending(envelope: dict) -> None:
    from apps.actions.live import notify_pending

    async_to_sync(notify_pending)(
        request_id=envelope["aggregate_id"],
        organisation_id=envelope.get("organisation_id"),
    )


def _on_approval_closed(envelope: dict) -> None:
    from apps.actions.live import notify_decided

    async_to_sync(notify_decided)(
        request_id=envelope["aggregate_id"],
        organisation_id=envelope.get("organisation_id"),
    )


def _on_workflow_run_requested(envelope: dict) -> None:
    from apps.workflows.services.execution.starter import start_dag_workflow

    raw = envelope.get("payload")
    payload = raw if isinstance(raw, dict) else {}
    async_to_sync(start_dag_workflow)(
        run_id=payload.get("run_id") or envelope.get("aggregate_id"),
        organisation_id=envelope.get("organisation_id"),
        correlation_id=str(envelope.get("correlation_id") or ""),
    )


def _on_message_received(envelope: dict) -> None:
    """Deliver it again, in case the webhook could not. Repeats are ignored."""

    from apps.messaging.models import Message
    from apps.messaging.services.conversation.delivery import deliver_message

    raw = envelope.get("payload")
    payload = raw if isinstance(raw, dict) else {}
    message = (
        Message.objects.select_related(
            "interaction", "channel__organisation", "channel__contact_centre"
        )
        .filter(
            pk=payload.get("message_id"),
            organisation_id=envelope.get("organisation_id"),
        )
        .first()
    )
    if message is None:
        return

    async_to_sync(deliver_message)(
        channel=message.channel, interaction=message.interaction, message=message
    )


def _is_messaging_event(event_type: str) -> bool:
    from apps.notifications.messaging.listeners.registry import handles

    return handles(event_type)


def _on_messaging_event(envelope: dict) -> None:
    """Transactional email/SMS: auth, invites, billing (see listeners/)."""

    from apps.notifications.messaging.listeners.registry import dispatch_event

    async_to_sync(dispatch_event)(envelope)


def _on_billing_usage_recorded(envelope: dict) -> None:
    """Push usage to Lago (S13). Idempotent via UsageEmissionAudit."""

    from apps.billing.services.lago.usage import push_usage_metric

    payload_raw = envelope.get("payload")
    payload = payload_raw if isinstance(payload_raw, dict) else {}
    async_to_sync(push_usage_metric)(
        organisation_id=str(envelope.get("organisation_id") or ""),
        payload=payload,
    )


def _on_billing_seats_changed(envelope: dict) -> None:
    """Keep the Lago recurring seat charge in sync with active memberships."""

    from apps.billing.services.plans.subscriptions import sync_subscription_seats

    async_to_sync(sync_subscription_seats)(
        organisation_id=str(envelope.get("organisation_id") or "")
    )


def _on_workflow_triggers(envelope: dict) -> None:
    from apps.workflows.services.execution.runs import start_bound_runs

    async_to_sync(start_bound_runs)(envelope)

"""Platform health metrics and outbox helpers."""

from __future__ import annotations

from django.db.models import Q, QuerySet
from django.utils import timezone

from apps.campaigns.models import DialAttempt
from apps.common.outbox import OutboxEvent
from apps.developer.models import WebhookHealth, WebhookSendAudit
from apps.organisations.models import Organisation


def resolve_org(org_query: str = "") -> Organisation | None:
    org_query = (org_query or "").strip()
    if not org_query:
        return None
    filters = Q(slug__iexact=org_query) | Q(slug__icontains=org_query)
    try:
        from uuid import UUID

        filters |= Q(pk=UUID(org_query))
    except ValueError, TypeError:
        pass
    return Organisation.objects.filter(filters).order_by("slug").first()


def health_metrics(*, org: Organisation | None = None) -> dict:
    stuck_statuses = [
        DialAttempt.Status.REQUESTED,
        DialAttempt.Status.DIALING,
        DialAttempt.Status.UNKNOWN,
    ]
    cutoff = timezone.now() - timezone.timedelta(hours=1)
    outbox = OutboxEvent.objects.all()
    webhooks = WebhookHealth.objects.all()
    dials = DialAttempt.objects.all()
    if org is not None:
        outbox = outbox.filter(organisation=org)
        webhooks = webhooks.filter(organisation=org)
        dials = dials.filter(organisation=org)

    oldest_pending = (
        outbox.filter(status=OutboxEvent.Status.PENDING)
        .order_by("created_at")
        .values_list("created_at", flat=True)
        .first()
    )
    oldest_pending_age_seconds = None
    if oldest_pending is not None:
        oldest_pending_age_seconds = int(
            (timezone.now() - oldest_pending).total_seconds()
        )

    return {
        "outbox_pending": outbox.filter(status=OutboxEvent.Status.PENDING).count(),
        "outbox_failed": outbox.filter(status=OutboxEvent.Status.FAILED).count(),
        "outbox_dead": outbox.filter(status=OutboxEvent.Status.DEAD).count(),
        "webhook_degraded": webhooks.exclude(
            status=WebhookHealth.Status.HEALTHY
        ).count(),
        "stuck_dials": dials.filter(
            status__in=stuck_statuses,
            created_at__lt=cutoff,
        ).count(),
        "webhook_send_failures": WebhookSendAudit.objects.filter(
            status=WebhookSendAudit.Status.FAILED,
            **({"organisation": org} if org is not None else {}),
        ).count(),
        "oldest_pending_age_seconds": oldest_pending_age_seconds,
    }


def outbox_events(
    *,
    status: str = "",
    org: Organisation | None = None,
    limit: int = 50,
) -> QuerySet[OutboxEvent]:
    qs = OutboxEvent.objects.select_related("organisation").order_by("-created_at")
    if org is not None:
        qs = qs.filter(organisation=org)
    if status:
        qs = qs.filter(status=status)
    else:
        qs = qs.filter(
            status__in=[
                OutboxEvent.Status.PENDING,
                OutboxEvent.Status.FAILED,
                OutboxEvent.Status.DEAD,
            ]
        )
    return qs[:limit]


def webhook_health_rows(
    *, org: Organisation | None = None, limit: int = 50
) -> QuerySet[WebhookHealth]:
    qs = WebhookHealth.objects.select_related("organisation").exclude(
        status=WebhookHealth.Status.HEALTHY
    )
    if org is not None:
        qs = qs.filter(organisation=org)
    return qs.order_by("-updated_at")[:limit]


def stuck_dial_attempts(
    *, org: Organisation | None = None, limit: int = 50
) -> QuerySet[DialAttempt]:
    cutoff = timezone.now() - timezone.timedelta(hours=1)
    qs = DialAttempt.objects.select_related("organisation", "campaign").filter(
        status__in=[
            DialAttempt.Status.REQUESTED,
            DialAttempt.Status.DIALING,
            DialAttempt.Status.UNKNOWN,
        ],
        created_at__lt=cutoff,
    )
    if org is not None:
        qs = qs.filter(organisation=org)
    return qs.order_by("created_at")[:limit]


def recent_webhook_send_failures(
    *, org: Organisation | None = None, limit: int = 30
) -> QuerySet[WebhookSendAudit]:
    qs = WebhookSendAudit.objects.select_related("organisation").filter(
        status=WebhookSendAudit.Status.FAILED
    )
    if org is not None:
        qs = qs.filter(organisation=org)
    return qs.order_by("-created_at")[:limit]


def failure_trend_chart(*, org: Organisation | None = None, days: int = 14) -> str:
    """Daily webhook send failures and failed/dead outbox events (bar chart JSON)."""
    from backoffice.metrics.helpers import daily_counts, series_chart

    sends = WebhookSendAudit.objects.filter(status=WebhookSendAudit.Status.FAILED)
    outbox = OutboxEvent.objects.filter(
        status__in=[OutboxEvent.Status.FAILED, OutboxEvent.Status.DEAD]
    )
    if org is not None:
        sends = sends.filter(organisation=org)
        outbox = outbox.filter(organisation=org)
    counts = {
        "webhook_sends": daily_counts(sends, "created_at", days).get("total", {}),
        "outbox": daily_counts(outbox, "created_at", days).get("total", {}),
    }
    return series_chart(
        counts,
        days,
        labels={
            "webhook_sends": "Webhook send failures",
            "outbox": "Outbox failed/dead",
        },
    )


def redrive_failed_outbox() -> int:
    from workers.outbox_tasks import redrive_failed_outbox_events

    return int(redrive_failed_outbox_events())


def requeue_outbox_events(event_ids) -> int:
    """Return specific FAILED or DEAD rows to PENDING for the next publisher pass."""

    return OutboxEvent.objects.filter(
        pk__in=list(event_ids),
        status__in=[OutboxEvent.Status.FAILED, OutboxEvent.Status.DEAD],
    ).update(status=OutboxEvent.Status.PENDING, next_retry_at=None)

"""Transactional outbox.

Domain state changes and their corresponding events are written in the same
database transaction. A separate publisher (``workers.outbox_tasks``) claims
unpublished rows and delivers them to the broker. This avoids the failure mode
where the database commits a change but the process crashes before the event is
published.
"""

import uuid
from typing import TYPE_CHECKING
from uuid import UUID

from django.db import models

from apps.common.models import UUIDModel


class OutboxEvent(UUIDModel):
    if TYPE_CHECKING:
        organisation_id: UUID

    """A durable domain event awaiting publication.

    The event envelope is assembled when the event is published so that the
    stored payload stays minimal and free of secrets.
    """

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        PUBLISHED = "published", "Published"
        FAILED = "failed", "Failed"
        DELIVERED = "delivered", "Delivered"
        DEAD = "dead", "Dead"

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.PROTECT,
        related_name="outbox_events",
    )
    aggregate_type = models.CharField(max_length=80)
    aggregate_id = models.UUIDField()
    event_type = models.CharField(max_length=100)
    schema_version = models.PositiveSmallIntegerField(default=1)
    payload = models.JSONField(default=dict, blank=True)
    correlation_id = models.UUIDField(default=uuid.uuid4)
    causation_id = models.CharField(max_length=255, blank=True)

    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.PENDING
    )
    attempts = models.PositiveIntegerField(default=0)
    last_error = models.TextField(blank=True)
    next_retry_at = models.DateTimeField(null=True, blank=True)
    occurred_at = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    published_at = models.DateTimeField(null=True, blank=True)

    class Meta(UUIDModel.Meta):  # type: ignore[misc]
        indexes = [
            models.Index(
                fields=["status", "created_at"],
                name="outbox_status_created_idx",
            ),
            models.Index(
                fields=["aggregate_type", "aggregate_id"],
                name="outbox_aggregate_idx",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.event_type} ({self.aggregate_type}:{self.aggregate_id})"

    def envelope(self) -> dict:
        """Build the canonical event envelope for publication."""

        return {
            "event_id": str(self.id),
            "event_type": self.event_type,
            "schema_version": self.schema_version,
            "organisation_id": str(self.organisation_id),
            "aggregate_type": self.aggregate_type,
            "aggregate_id": str(self.aggregate_id),
            "occurred_at": self.occurred_at.isoformat(),
            "recorded_at": self.created_at.isoformat(),
            "correlation_id": str(self.correlation_id),
            "causation_id": self.causation_id or None,
            "payload": self.payload,
        }


def write_outbox_event(
    *,
    organisation,
    aggregate_type: str,
    aggregate_id,
    event_type: str,
    payload: dict | None = None,
    occurred_at=None,
    correlation_id=None,
    causation_id: str = "",
    schema_version: int = 1,
) -> OutboxEvent:
    """Insert an outbox row.

    Call this inside the same ``atomic_core`` as the state change it
    describes. ``organisation`` may be an instance or a primary key.
    """

    return OutboxEvent.objects.create(
        **_outbox_kwargs(
            organisation=organisation,
            aggregate_type=aggregate_type,
            aggregate_id=aggregate_id,
            event_type=event_type,
            payload=payload,
            occurred_at=occurred_at,
            correlation_id=correlation_id,
            causation_id=causation_id,
            schema_version=schema_version,
        )
    )


def _outbox_kwargs(
    *,
    organisation,
    aggregate_type: str,
    aggregate_id,
    event_type: str,
    payload: dict | None,
    occurred_at,
    correlation_id,
    causation_id: str,
    schema_version: int,
) -> dict:
    from django.utils import timezone

    kwargs = {
        "aggregate_type": aggregate_type,
        "aggregate_id": aggregate_id,
        "event_type": event_type,
        "schema_version": schema_version,
        "payload": payload or {},
        "occurred_at": occurred_at or timezone.now(),
        "causation_id": causation_id,
    }

    if isinstance(organisation, models.Model):
        kwargs["organisation"] = organisation
    else:
        kwargs["organisation_id"] = organisation

    if correlation_id is not None:
        kwargs["correlation_id"] = correlation_id

    return kwargs


async def awrite_outbox_event(
    *,
    organisation,
    aggregate_type: str,
    aggregate_id,
    event_type: str,
    payload: dict | None = None,
    occurred_at=None,
    correlation_id=None,
    causation_id: str = "",
    schema_version: int = 1,
) -> OutboxEvent:
    """Insert a standalone outbox row from async code.

    Only use this when the event is the sole write. When it describes a state
    change, write it with ``write_outbox_event`` inside that change's
    ``atomic_core``. ``organisation`` may be an instance or a primary key.
    """

    return await OutboxEvent.objects.acreate(
        **_outbox_kwargs(
            organisation=organisation,
            aggregate_type=aggregate_type,
            aggregate_id=aggregate_id,
            event_type=event_type,
            payload=payload,
            occurred_at=occurred_at,
            correlation_id=correlation_id,
            causation_id=causation_id,
            schema_version=schema_version,
        )
    )


def outbox_backoff_seconds(attempts: int, *, cap: int = 300) -> int:
    """Exponential backoff (2^attempts, capped) for retryable outbox rows."""

    return min(2 ** max(attempts - 1, 0), cap)


def outbox_max_attempts() -> int:
    try:  # keep this module free of a hard django settings import
        from django.conf import settings

        return int(getattr(settings, "OUTBOX_MAX_ATTEMPTS", 20))
    except Exception:  # noqa: BLE001
        return 20

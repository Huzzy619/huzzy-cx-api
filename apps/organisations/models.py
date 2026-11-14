"""Organisation tenant boundary models."""

from __future__ import annotations

from django.db import models

from apps.common.models import TimestampedModel, UUIDModel


class Organisation(UUIDModel, TimestampedModel):
    class Status(models.TextChoices):
        PROVISIONING = "provisioning", "Provisioning"
        ACTIVE = "active", "Active"
        SUSPENDED = "suspended", "Suspended"
        DEACTIVATED = "deactivated", "Deactivated"

    name = models.CharField(max_length=255)
    slug = models.SlugField(max_length=100, unique=True, db_index=True)
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.ACTIVE,
        db_index=True,
    )
    country_code = models.CharField(max_length=2, default="NG")
    default_timezone = models.CharField(max_length=50, default="Africa/Lagos")
    retention_days = models.PositiveIntegerField(default=90)
    allowed_channels = models.JSONField(default=list)
    metadata = models.JSONField(default=dict, blank=True)
    # Svix Application uid (org_{id}); set once the Application is provisioned.
    svix_app_uid = models.CharField(max_length=80, blank=True, default="")
    # Receipts and invoices go here; when empty, to owners and finance approvers.
    billing_email = models.EmailField(max_length=255, blank=True, default="")

    class Meta:
        indexes = [
            models.Index(fields=["status"], name="org_status_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.name} ({self.slug})"

    @property
    def webhook_app_uid(self) -> str:
        return self.svix_app_uid or f"org_{self.id}"

    @property
    def is_active(self) -> bool:
        return self.status == self.Status.ACTIVE

    @property
    def timezone(self) -> str:
        """Backward-compatible alias used by campaign scheduling."""
        return self.default_timezone

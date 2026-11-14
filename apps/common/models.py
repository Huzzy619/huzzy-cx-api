"""Abstract model building blocks shared across domains."""

import uuid

from django.db import models


class UUIDModel(models.Model):
    """Gives a model a UUID primary key.

    Externally visible records use UUIDs so sequential internal identifiers
    are never leaked across the API boundary.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    class Meta:
        abstract = True


class TimestampedModel(models.Model):
    """Adds creation and update timestamps."""

    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class TenantScopedModel(models.Model):
    """Abstract base for records owned by exactly one organisation.

    A plain Django foreign key does not guarantee that two related rows share
    an organisation. Code that creates relationships between tenant-scoped
    records must validate the organisation explicitly (see
    ``apps.common.tenancy``) and critical paths should add composite database
    constraints.
    """

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.PROTECT,
        related_name="%(app_label)s_%(class)s_set",
    )

    class Meta:
        abstract = True


class ProviderLog(UUIDModel, TimestampedModel):
    """Raw inbound webhook / provider payloads for audit and replay.

    Teeket-shaped: persist first, process async, mark ``resolved`` when done.
    """

    class Providers(models.TextChoices):
        PAYSTACK = "paystack", "Paystack"
        LAGO = "lago", "Lago"

    provider = models.CharField(max_length=20, choices=Providers.choices)
    kind = models.CharField(max_length=100, blank=True, default="")
    data = models.JSONField(null=True, blank=True)
    resolved = models.BooleanField(default=False, db_index=True)
    exception = models.TextField(blank=True, default="")

    class Meta:
        indexes = [
            models.Index(
                fields=["provider", "-created_at"],
                name="provlog_provider_created_idx",
            ),
            models.Index(
                fields=["resolved", "provider"],
                name="provlog_resolved_provider_idx",
            ),
        ]

    def __str__(self) -> str:
        return f"ProviderLog({self.provider}:{self.kind or 'unknown'})"

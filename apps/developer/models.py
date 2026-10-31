"""Service accounts and developer API keys."""

from __future__ import annotations

import hashlib
import secrets

from django.db import models

from apps.common.models import TimestampedModel, UUIDModel
from apps.organisations.models import Organisation


class ServiceAccount(UUIDModel, TimestampedModel):
    class ServiceType(models.TextChoices):
        LIVEKIT_WORKER = "livekit_worker", "LiveKit Real-time Voice Worker"
        CELERY_PIPELINE = "celery_pipeline", "Asynchronous Processing Worker"
        CUSTOM_INTEGRATION = "custom_integration", "Enterprise Core Connector"

    organisation = models.ForeignKey(
        Organisation,
        on_delete=models.CASCADE,
        related_name="service_accounts",
    )
    name = models.CharField(max_length=100)
    service_type = models.CharField(
        max_length=30, choices=ServiceType.choices
    )
    client_id = models.CharField(max_length=64, unique=True, db_index=True)
    secret_hash = models.CharField(max_length=128)
    scopes = models.JSONField(default=list)
    is_active = models.BooleanField(default=True, db_index=True)

    def __str__(self) -> str:
        return f"{self.name} ({self.client_id})"


class APIKey(UUIDModel, TimestampedModel):
    organisation = models.ForeignKey(
        Organisation,
        on_delete=models.CASCADE,
        related_name="api_keys",
    )
    name = models.CharField(max_length=100)
    key_prefix = models.CharField(max_length=32, db_index=True)
    key_hash = models.CharField(max_length=64, unique=True, db_index=True)
    scopes = models.JSONField(default=list)
    is_active = models.BooleanField(default=True, db_index=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    last_used_at = models.DateTimeField(null=True, blank=True)

    def __str__(self) -> str:
        return f"{self.name} ({self.key_prefix})"

    @classmethod
    def generate(
        cls,
        organisation,
        name: str,
        scopes: list[str],
        expires_at=None,
    ):
        prefix = f"kora_{secrets.token_hex(4)}"
        secret = secrets.token_urlsafe(32)
        plaintext = f"{prefix}_{secret}"
        key_hash = hashlib.sha256(plaintext.encode("utf-8")).hexdigest()

        instance = cls.objects.create(
            organisation=organisation,
            name=name,
            key_prefix=prefix,
            key_hash=key_hash,
            scopes=scopes,
            expires_at=expires_at,
        )
        return instance, plaintext

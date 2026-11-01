"""Service accounts and developer API keys."""

from __future__ import annotations

import hashlib
import hmac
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

    @classmethod
    def issue(cls, organisation, name: str, service_type: str, scopes: list[str]):
        client_id = f"svc_{secrets.token_hex(8)}"
        secret = secrets.token_urlsafe(32)
        account = cls.objects.create(
            organisation=organisation,
            name=name,
            service_type=service_type,
            client_id=client_id,
            secret_hash=hashlib.sha256(secret.encode("utf-8")).hexdigest(),
            scopes=scopes,
        )
        return account, secret

    @classmethod
    def authenticate(cls, *, client_id: str, client_secret: str):
        account = cls.objects.select_related("organisation").filter(
            client_id=client_id,
            is_active=True,
        ).first()
        if account is None:
            return None
        digest = hashlib.sha256(client_secret.encode("utf-8")).hexdigest()
        if not hmac.compare_digest(digest, account.secret_hash):
            return None
        return account


class APIKey(UUIDModel, TimestampedModel):
    class Environment(models.TextChoices):
        LIVE = "live", "Live"
        TEST = "test", "Test"

    organisation = models.ForeignKey(
        Organisation,
        on_delete=models.CASCADE,
        related_name="api_keys",
    )
    name = models.CharField(max_length=100)
    key_prefix = models.CharField(max_length=32, db_index=True)
    key_hash = models.CharField(max_length=64, unique=True, db_index=True)
    scopes = models.JSONField(default=list)
    environment = models.CharField(
        max_length=8,
        choices=Environment.choices,
        default=Environment.LIVE,
    )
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
        environment: str | None = None,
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
            environment=environment or cls.Environment.LIVE,
            expires_at=expires_at,
        )
        return instance, plaintext

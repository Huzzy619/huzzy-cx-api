"""Service accounts and developer API keys."""

import hashlib
import hmac
import secrets
from typing import TYPE_CHECKING
from uuid import UUID

from django.conf import settings
from django.db import models

from apps.common.models import BaseModel
from apps.organisations.models import Organisation


class ServiceAccount(BaseModel):
    if TYPE_CHECKING:
        organisation_id: UUID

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
    service_type = models.CharField(max_length=30, choices=ServiceType.choices)
    client_id = models.CharField(max_length=64, unique=True, db_index=True)
    secret_hash = models.CharField(max_length=128)
    scopes = models.JSONField(default=list)
    is_active = models.BooleanField(default=True, db_index=True)

    def __str__(self) -> str:
        return f"{self.name} ({self.client_id})"

    @classmethod
    def _new_credentials(cls) -> tuple[dict, str]:
        secret = secrets.token_urlsafe(32)
        fields = {
            "client_id": f"svc_{secrets.token_hex(8)}",
            "secret_hash": hashlib.sha256(secret.encode("utf-8")).hexdigest(),
        }
        return fields, secret

    @classmethod
    def issue(cls, organisation, name: str, service_type: str, scopes: list[str]):
        fields, secret = cls._new_credentials()
        account = cls.objects.create(
            organisation=organisation,
            name=name,
            service_type=service_type,
            scopes=scopes,
            **fields,
        )
        return account, secret

    @classmethod
    async def aissue(
        cls, organisation, name: str, service_type: str, scopes: list[str]
    ):
        fields, secret = cls._new_credentials()
        account = await cls.objects.acreate(
            organisation=organisation,
            name=name,
            service_type=service_type,
            scopes=scopes,
            **fields,
        )
        return account, secret

    @classmethod
    def authenticate(cls, *, client_id: str, client_secret: str):
        account = (
            cls.objects.select_related("organisation")
            .filter(
                client_id=client_id,
                is_active=True,
            )
            .first()
        )
        return account if cls._secret_matches(account, client_secret) else None

    @classmethod
    async def aauthenticate(cls, *, client_id: str, client_secret: str):
        account = (
            await cls.objects.select_related("organisation")
            .filter(
                client_id=client_id,
                is_active=True,
            )
            .afirst()
        )
        return account if cls._secret_matches(account, client_secret) else None

    @staticmethod
    def _secret_matches(account, client_secret: str) -> bool:
        if account is None:
            return False
        digest = hashlib.sha256(client_secret.encode("utf-8")).hexdigest()
        return hmac.compare_digest(digest, account.secret_hash)


class APIKey(BaseModel):
    if TYPE_CHECKING:
        organisation_id: UUID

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
    revoked_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="created_api_keys",
    )

    def __str__(self) -> str:
        return f"{self.name} ({self.key_prefix})"

    def revoke(self) -> None:
        from django.utils import timezone

        self.is_active = False
        self.revoked_at = timezone.now()
        self.save(update_fields=["is_active", "revoked_at", "updated_at"])

    async def arevoke(self) -> None:
        from django.utils import timezone

        self.is_active = False
        self.revoked_at = timezone.now()
        await self.asave(update_fields=["is_active", "revoked_at", "updated_at"])

    @classmethod
    def _new_key(
        cls,
        organisation,
        name: str,
        scopes: list[str],
        expires_at=None,
        environment: str | None = None,
        created_by_id=None,
    ) -> tuple[dict, str]:
        env = environment or cls.Environment.LIVE
        # kora_live_<8 hex> / kora_test_<8 hex>; the full token appends the secret.
        prefix = f"kora_{env}_{secrets.token_hex(4)}"
        secret = secrets.token_urlsafe(32)
        plaintext = f"{prefix}_{secret}"
        fields = {
            "organisation": organisation,
            "name": name,
            "key_prefix": prefix,
            "key_hash": hashlib.sha256(plaintext.encode("utf-8")).hexdigest(),
            "scopes": scopes,
            "environment": env,
            "expires_at": expires_at,
            "created_by_id": created_by_id,
        }
        return fields, plaintext

    @classmethod
    def generate(cls, organisation, name: str, scopes: list[str], **options):
        fields, plaintext = cls._new_key(organisation, name, scopes, **options)
        return cls.objects.create(**fields), plaintext

    @classmethod
    async def agenerate(cls, organisation, name: str, scopes: list[str], **options):
        fields, plaintext = cls._new_key(organisation, name, scopes, **options)
        return await cls.objects.acreate(**fields), plaintext


class WebhookHealth(BaseModel):
    if TYPE_CHECKING:
        organisation_id: UUID

    """Outbound webhook health for one organisation.

    Written by the signed Svix operational webhook. Kora never stores customer
    endpoint URLs or signing secrets; Svix owns those.
    """

    class Status(models.TextChoices):
        HEALTHY = "healthy", "Healthy"
        DEGRADED = "degraded", "Degraded"
        DISABLED = "disabled", "Disabled"

    organisation = models.OneToOneField(
        Organisation,
        on_delete=models.CASCADE,
        related_name="webhook_health",
    )
    status = models.CharField(
        max_length=12, choices=Status.choices, default=Status.HEALTHY
    )
    endpoint_id = models.CharField(max_length=100, blank=True)
    last_event_type = models.CharField(max_length=60, blank=True)
    last_failure_at = models.DateTimeField(null=True, blank=True)
    last_disabled_at = models.DateTimeField(null=True, blank=True)
    last_message = models.CharField(max_length=255, blank=True)

    def __str__(self) -> str:
        return f"{self.organisation_id}: {self.status}"


class WebhookSendAudit(BaseModel):
    """One Svix ``message.create`` per outbox event (idempotent by outbox id)."""

    class Status(models.TextChoices):
        SENT = "sent", "Sent"
        FAILED = "failed", "Failed"

    organisation = models.ForeignKey(
        Organisation,
        on_delete=models.CASCADE,
        related_name="webhook_send_audits",
    )
    outbox_id = models.UUIDField(unique=True, db_index=True)
    event_type = models.CharField(max_length=100)
    idempotency_key = models.CharField(max_length=100)
    svix_msg_id = models.CharField(max_length=100, blank=True)
    status = models.CharField(
        max_length=10, choices=Status.choices, default=Status.SENT
    )
    attempts = models.PositiveIntegerField(default=1)
    last_error = models.TextField(blank=True)

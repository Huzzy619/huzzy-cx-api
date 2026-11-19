"""Abstract model building blocks shared across domains."""

import json
import uuid

from asgiref.sync import sync_to_async
from django.db import models
from django.forms.models import model_to_dict
from django.utils import timezone


class UUIDModel(models.Model):
    """Gives a model a UUID primary key.

    Externally visible records use UUIDs so sequential internal identifiers
    are never leaked across the API boundary.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    class Meta:
        abstract = True


class BaseManager(models.Manager):
    def get_queryset(self):
        return super().get_queryset().filter(archived_at=None)


class BaseModel(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)
    archived_at = models.DateTimeField(null=True, blank=True)

    objects = BaseManager()
    super_objects = models.Manager()

    class Meta:
        abstract = True

    def to_dict(self, fields=None, exclude=None) -> dict:
        data = model_to_dict(self, fields=fields, exclude=exclude)

        # ``model_to_dict`` skips non-editable fields, which drops the primary key
        # (``id`` is ``editable=False``). Consumers of these payloads (e.g. the
        # RabbitMQ listeners) need it to identify the record.
        pk_name = self._meta.pk.name  # type: ignore[union-attr]
        if (fields is None or pk_name in fields) and (
            exclude is None or pk_name not in exclude
        ):
            data[pk_name] = self.pk

        return data

    async def ato_dict(self, fields=None, exclude=None) -> dict:
        return await sync_to_async(self.to_dict)(fields=fields, exclude=exclude)

    def soft_delete(self):
        self.archived_at = timezone.now()
        self.save(update_fields=["archived_at"])

    async def asoft_delete(self):
        self.archived_at = timezone.now()
        await self.asave(update_fields=["archived_at"])

    def restore(self):
        self.archived_at = None
        self.save(update_fields=["archived_at"])

    async def arestore(self):
        self.archived_at = None
        await self.asave(update_fields=["archived_at"])

    def to_json(self, fields=None, exclude=None):
        return json.loads(
            json.dumps(self.to_dict(fields=fields, exclude=exclude), default=str)
        )

    async def ato_json(self, fields=None, exclude=None):
        return json.loads(
            json.dumps(await self.ato_dict(fields=fields, exclude=exclude), default=str)
        )


class ProviderLog(BaseModel):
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

    class Meta(BaseModel.Meta):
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

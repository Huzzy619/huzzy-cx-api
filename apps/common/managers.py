"""Tenant-scoped ORM helpers."""

from __future__ import annotations

from django.db import models


class TenantQuerySet(models.QuerySet):
    def for_tenant(self, organisation_id: str):
        return self.filter(organisation_id=organisation_id)


class TenantManager(models.Manager):
    def get_queryset(self):
        return TenantQuerySet(self.model, using=self._db)

    def for_tenant(self, organisation_id: str):
        return self.get_queryset().for_tenant(organisation_id)

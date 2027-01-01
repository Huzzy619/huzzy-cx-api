"""Audit events.

Audit rows record who did what to which resource. They are append-only at the
application level and never store secrets or full sensitive payloads.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from django.db import models

from apps.common.models import BaseModel, UUIDModel


class AuditEvent(UUIDModel):
    class ActorType(models.TextChoices):
        USER = "user", "User"
        AGENT = "agent", "Agent"
        SYSTEM = "system", "System"
        AI = "ai", "AI"
        INTEGRATION = "integration", "Integration"

    if TYPE_CHECKING:
        _actor_label: str

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.PROTECT,
        related_name="audit_events",
    )
    actor_type = models.CharField(max_length=20, choices=ActorType.choices)
    actor_id = models.CharField(max_length=255, blank=True)
    action = models.CharField(max_length=120)
    resource_type = models.CharField(max_length=80)
    resource_id = models.CharField(max_length=255, blank=True)
    occurred_at = models.DateTimeField()
    correlation_id = models.UUIDField(default=uuid.uuid4)
    metadata = models.JSONField(default=dict, blank=True)

    class Meta(UUIDModel.Meta):  # type: ignore[misc]
        indexes = [
            models.Index(
                fields=["organisation", "-occurred_at"],
                name="audit_org_occurred_idx",
            ),
            models.Index(
                fields=["resource_type", "resource_id"],
                name="audit_resource_idx",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.action}:{self.resource_type}:{self.resource_id}"


def record_audit_event(
    *,
    organisation,
    actor_type: str,
    action: str,
    resource_type: str,
    resource_id: str = "",
    actor_id: str = "",
    correlation_id=None,
    metadata: dict | None = None,
) -> AuditEvent:
    """Write an audit row. Use inside an ``atomic_core``; async code uses
    ``arecord_audit_event``."""

    return AuditEvent.objects.create(
        **_audit_kwargs(
            organisation=organisation,
            actor_type=actor_type,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            actor_id=actor_id,
            correlation_id=correlation_id,
            metadata=metadata,
        )
    )


async def arecord_audit_event(
    *,
    organisation,
    actor_type: str,
    action: str,
    resource_type: str,
    resource_id: str = "",
    actor_id: str = "",
    correlation_id=None,
    metadata: dict | None = None,
) -> AuditEvent:
    return await AuditEvent.objects.acreate(
        **_audit_kwargs(
            organisation=organisation,
            actor_type=actor_type,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            actor_id=actor_id,
            correlation_id=correlation_id,
            metadata=metadata,
        )
    )


def _audit_kwargs(
    *,
    organisation,
    actor_type: str,
    action: str,
    resource_type: str,
    resource_id: str,
    actor_id: str,
    correlation_id,
    metadata: dict | None,
) -> dict:
    from django.utils import timezone

    kwargs = {
        "organisation": organisation,
        "actor_type": actor_type,
        "actor_id": actor_id,
        "action": action,
        "resource_type": resource_type,
        "resource_id": resource_id,
        "occurred_at": timezone.now(),
        "metadata": metadata or {},
    }

    if correlation_id is not None:
        kwargs["correlation_id"] = correlation_id

    return kwargs


class SecurityAuditEvent(BaseModel):
    """Immutable security and IAM audit trail."""

    if TYPE_CHECKING:
        _actor_label: str

    class Action(models.TextChoices):
        LOGIN_SUCCESS = "auth.login.success", "Login Succeeded"
        LOGIN_FAILURE = "auth.login.failed", "Login Failed"
        MFA_CHALLENGE_FAILED = "auth.mfa.failed", "MFA Verification Failed"
        SESSION_REVOKED = "auth.session.revoked", "Session Explicitly Revoked"
        MFA_FACTOR_ADDED = "auth.mfa.factor_added", "MFA Method Added"
        MFA_FACTOR_REMOVED = "auth.mfa.factor_removed", "MFA Method Removed"
        MFA_PROMPT_SNOOZED = "auth.mfa.prompt_snoozed", "MFA Setup Prompt Snoozed"
        PASSWORD_CHANGED = "auth.password.changed", "Password Changed"
        PASSWORD_RESET = "auth.password.reset", "Password Reset"
        EMAIL_VERIFIED = "auth.email.verified", "Email Verified"
        USER_INVITED = "user.invited", "New User Invited"
        USER_ROLE_CHANGED = "user.role_changed", "User Role Modified"
        USER_SUSPENDED = "user.suspended", "User Suspended"
        API_KEY_CREATED = "api_key.created", "Developer Key Provisioned"
        API_KEY_REVOKED = "api_key.revoked", "Developer Key Revoked"
        TENANT_ISOLATION_VIOLATION = (
            "security.isolation.breach_attempt",
            "Cross-Tenant Access Attempt",
        )

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.CASCADE,
        related_name="security_audit_events",
        db_index=True,
    )
    actor_id = models.CharField(max_length=64, db_index=True)
    action = models.CharField(max_length=64, choices=Action.choices, db_index=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.TextField(blank=True)
    resource_type = models.CharField(max_length=64, blank=True)
    resource_id = models.CharField(max_length=64, blank=True)
    payload = models.JSONField(default=dict)

    def __str__(self) -> str:
        return f"{self.action}:{self.resource_type}:{self.resource_id}"

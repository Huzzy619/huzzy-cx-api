"""High-risk actions. Kora records the approval; the enterprise API is the ledger."""

from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import UUID

from django.db import models

from apps.common.models import BaseModel

if TYPE_CHECKING:
    from django.db.models.manager import RelatedManager


class HighRiskActionDefinition(BaseModel):
    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.CASCADE,
        related_name="high_risk_actions",
    )
    code = models.CharField(max_length=80)
    input_schema = models.JSONField(default=dict, blank=True)
    currency = models.CharField(max_length=3, default="NGN")
    policy_version = models.PositiveIntegerField(default=1)
    tiers = models.JSONField(default=list, blank=True)
    maximum_amount = models.DecimalField(max_digits=14, decimal_places=2)
    requires_verified_customer = models.BooleanField(default=True)
    allow_ai_initiation = models.BooleanField(default=False)
    compensate_api_ref = models.CharField(max_length=255, blank=True)
    approval_sla_hours = models.PositiveIntegerField(default=24)
    is_active = models.BooleanField(default=True)

    class Meta(BaseModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["organisation", "code"],
                name="uniq_hra_def_code",
            ),
        ]

    def save(self, *args, **kwargs):
        if self.pk:
            previous = (
                type(self)
                .objects.filter(pk=self.pk)
                .values_list("tiers", flat=True)
                .first()
            )
            if previous is not None and previous != self.tiers:
                self.policy_version += 1

        super().save(*args, **kwargs)


class ActionRequest(BaseModel):
    class Status(models.TextChoices):
        PENDING_APPROVAL = "pending_approval", "Pending approval"
        APPROVED = "approved", "Approved"
        EXECUTING = "executing", "Executing"
        SUCCEEDED = "succeeded", "Succeeded"
        FAILED = "failed", "Failed"
        UNKNOWN = "unknown", "Unknown"
        REJECTED = "rejected", "Rejected"

    class Initiator(models.TextChoices):
        USER = "user", "User"
        AI_AGENT = "ai_agent", "AI agent"

    class Origin(models.TextChoices):
        DESK = "desk", "Desk"
        WORKFLOW = "workflow", "Workflow"
        ASK_KORA = "ask_kora", "Ask Kora"

    if TYPE_CHECKING:
        organisation_id: UUID
        interaction_id: UUID | None
        definition_id: UUID
        initiator_user_id: UUID | None
        decisions: RelatedManager[ApprovalDecision]
        attempts: RelatedManager[ExecutionAttempt]

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.CASCADE,
        related_name="action_requests",
    )
    # Empty for an Ask Kora plan step that isn't about one conversation.
    interaction = models.ForeignKey(
        "interactions.Interaction",
        on_delete=models.PROTECT,
        related_name="action_requests",
        null=True,
        blank=True,
    )
    definition = models.ForeignKey(
        HighRiskActionDefinition,
        on_delete=models.PROTECT,
        related_name="requests",
    )
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    currency = models.CharField(max_length=3, default="NGN")
    payload = models.JSONField(default=dict, blank=True)
    initiator_user = models.ForeignKey(
        "identity.User",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="initiated_actions",
    )
    initiated_by = models.CharField(
        max_length=16,
        choices=Initiator.choices,
        default=Initiator.USER,
    )
    status = models.CharField(
        max_length=24,
        choices=Status.choices,
        default=Status.PENDING_APPROVAL,
    )
    policy_snapshot = models.JSONField(default=dict, blank=True)
    correlation_id = models.UUIDField()
    workflow_run_id = models.UUIDField(null=True, blank=True)
    origin = models.CharField(
        max_length=12, choices=Origin.choices, default=Origin.DESK
    )
    # The Ask Kora plan step waiting on this approval (AK08, ASK-PLAN-23).
    plan_step = models.ForeignKey(
        "assistant.PlanStep",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="approval_requests",
    )

    class Meta(BaseModel.Meta):
        indexes = [
            models.Index(
                fields=["organisation", "status"],
                name="hra_req_org_status",
            ),
        ]


class ApprovalDecision(BaseModel):
    class Decision(models.TextChoices):
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"

    class Channel(models.TextChoices):
        """Where the decision was made (M10 audit)."""

        WEB = "web", "Web console"
        APP = "app", "Mobile app"
        NOTIFICATION = "notification", "Mobile notification"

    if TYPE_CHECKING:
        request_id: UUID
        approver_id: UUID
        device_session_id: UUID | None

    request = models.ForeignKey(
        ActionRequest,
        on_delete=models.CASCADE,
        related_name="decisions",
    )
    approver = models.ForeignKey(
        "identity.User",
        on_delete=models.PROTECT,
        related_name="action_decisions",
    )
    role = models.CharField(max_length=20)
    decision = models.CharField(max_length=16, choices=Decision.choices)
    decided_at = models.DateTimeField()
    reason = models.CharField(max_length=500, blank=True)
    channel = models.CharField(
        max_length=16, choices=Channel.choices, default=Channel.WEB
    )
    # "biometric" or "device_passcode" for a phone approval; "device_unlock" for a
    # reject from the notification; blank on the web (MOB-BE-14).
    step_up_method = models.CharField(max_length=24, blank=True)
    device_session = models.ForeignKey(
        "identity.DeviceSession",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="approval_decisions",
    )

    class Meta(BaseModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["request", "approver"],
                name="uniq_hra_approver",
            ),
        ]


class ExecutionAttempt(BaseModel):
    class Outcome(models.TextChoices):
        SUCCEEDED = "succeeded", "Succeeded"
        FAILED = "failed", "Failed"
        UNKNOWN = "unknown", "Unknown"

    request = models.ForeignKey(
        ActionRequest,
        on_delete=models.CASCADE,
        related_name="attempts",
    )
    index = models.PositiveIntegerField()
    idempotency_key = models.CharField(max_length=80)
    http_status = models.PositiveIntegerField(null=True, blank=True)
    outcome = models.CharField(max_length=16, choices=Outcome.choices)
    reconcile_result = models.CharField(max_length=32, blank=True)
    summary = models.JSONField(default=dict, blank=True)

    class Meta(BaseModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["request", "index"],
                name="uniq_exec_index",
            ),
            models.UniqueConstraint(
                fields=["idempotency_key"],
                name="uniq_exec_idem",
            ),
        ]

"""Canvas workflows. A published version is the graph the designer saved."""

from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import UUID

from django.conf import settings
from django.db import models

from apps.common.models import BaseModel

if TYPE_CHECKING:
    from django.db.models.manager import RelatedManager


class WorkflowDefinition(BaseModel):
    if TYPE_CHECKING:
        versions: RelatedManager[WorkflowDefinitionVersion]

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        ACTIVE = "active", "Active"

    if TYPE_CHECKING:
        active_version_id: UUID | None
        triggers: RelatedManager[WorkflowTriggerBinding]

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.CASCADE,
        related_name="workflow_definitions",
    )
    name = models.CharField(max_length=160)
    channel_scope = models.CharField(max_length=32, default="any")
    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.DRAFT,
    )
    draft_json = models.JSONField(default=dict, blank=True)
    # S20 (DAG-30/31): after publish there is no open draft until the designer
    # explicitly creates one from a version. db_default keeps older code working.
    draft_open = models.BooleanField(default=True, db_default=True)
    draft_from_version = models.PositiveIntegerField(null=True, blank=True)
    active_version = models.ForeignKey(
        "workflows.WorkflowDefinitionVersion",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )

    class Meta(BaseModel.Meta):
        indexes = [
            models.Index(
                fields=["organisation", "status"],
                name="wf_def_org_status",
            ),
        ]


class WorkflowDefinitionVersion(BaseModel):
    definition = models.ForeignKey(
        WorkflowDefinition,
        on_delete=models.CASCADE,
        related_name="versions",
    )
    version_int = models.PositiveIntegerField()
    dag_json = models.JSONField(default=dict)
    expression_schema_ver = models.PositiveSmallIntegerField(default=1)
    published_at = models.DateTimeField()
    published_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="published_workflow_versions",
    )

    class Meta(BaseModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["definition", "version_int"],
                name="uniq_wf_def_ver",
            ),
        ]


class WorkflowTriggerBinding(BaseModel):
    if TYPE_CHECKING:
        definition_id: UUID

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.CASCADE,
        related_name="workflow_triggers",
    )
    definition = models.ForeignKey(
        WorkflowDefinition,
        on_delete=models.CASCADE,
        related_name="triggers",
    )
    event_type = models.CharField(max_length=100)
    filter_expr = models.TextField(blank=True)

    class Meta(BaseModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["definition"],
                name="uniq_wf_bind_def",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organisation", "event_type"],
                name="wf_bind_org_evt",
            ),
        ]


class WorkflowRun(BaseModel):
    if TYPE_CHECKING:
        organisation_id: UUID

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        RUNNING = "running", "Running"
        SUCCEEDED = "succeeded", "Succeeded"
        FAILED = "failed", "Failed"
        REJECTED = "rejected", "Rejected"

    if TYPE_CHECKING:
        definition_id: UUID
        dag_version_id: UUID
        nodes: RelatedManager[WorkflowRunNode]

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.CASCADE,
        related_name="workflow_runs",
    )
    definition = models.ForeignKey(
        WorkflowDefinition,
        on_delete=models.PROTECT,
        related_name="runs",
    )
    dag_version = models.ForeignKey(
        WorkflowDefinitionVersion,
        on_delete=models.PROTECT,
        related_name="runs",
    )
    temporal_workflow_id = models.CharField(max_length=80)
    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.PENDING,
    )
    state_json = models.JSONField(default=dict, blank=True)
    snapshot = models.JSONField(default=dict, blank=True)
    correlation_id = models.UUIDField()

    class Meta(BaseModel.Meta):
        indexes = [
            models.Index(
                fields=["organisation", "status"],
                name="wf_run_org_status",
            ),
        ]


class WorkflowRunNode(BaseModel):
    class Status(models.TextChoices):
        RUNNING = "running", "Running"
        SUCCEEDED = "succeeded", "Succeeded"
        FAILED = "failed", "Failed"

    if TYPE_CHECKING:
        run_id: UUID

    run = models.ForeignKey(
        WorkflowRun,
        on_delete=models.CASCADE,
        related_name="nodes",
    )
    node_id = models.CharField(max_length=80)
    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.RUNNING,
    )
    input_summary = models.JSONField(default=dict, blank=True)
    output_summary = models.JSONField(default=dict, blank=True)
    error = models.TextField(blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta(BaseModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["run", "node_id"],
                name="uniq_wf_run_node",
            ),
        ]

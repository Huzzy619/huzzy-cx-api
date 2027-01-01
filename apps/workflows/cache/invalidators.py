"""Clears cached workflows when a definition, trigger or version changes."""

from apps.common.cache_layer import invalidates_on
from apps.workflows.cache import workflows_changed
from apps.workflows.models import (
    WorkflowDefinition,
    WorkflowDefinitionVersion,
    WorkflowTriggerBinding,
)


@invalidates_on(WorkflowDefinition, WorkflowTriggerBinding)
def workflow_changed(row, *, deleted):
    workflows_changed(row.organisation_id)


@invalidates_on(WorkflowDefinitionVersion)
def workflow_version_changed(version, *, deleted):
    organisation_id = (
        WorkflowDefinition.super_objects.filter(pk=version.definition_id)
        .values_list("organisation_id", flat=True)
        .first()
    )
    if organisation_id:
        workflows_changed(organisation_id)

"""Simple vs orchestrated binding resolution (permanent dual mode)."""

from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from apps.workflows.models import WorkflowDefinition

Mode = Literal["orchestrated", "simple", "unbound"]


@dataclass(frozen=True)
class BindingMode:
    mode: Mode
    workflow_definition_id: UUID | None = None
    workflow_version_id: UUID | None = None
    reason: str = ""


def resolve_workflow_bind(
    *,
    organisation_id,
    workflow_definition_id: UUID | None,
    has_simple_agent: bool,
) -> BindingMode:
    """Prefer a published workflow when bound; else agent-direct; else unbound."""

    if workflow_definition_id:
        definition = (
            WorkflowDefinition.objects.filter(
                pk=workflow_definition_id,
                organisation_id=organisation_id,
            )
            .select_related("active_version")
            .first()
        )

        if (
            definition is not None
            and definition.active_version_id
            and definition.status == WorkflowDefinition.Status.ACTIVE
        ):
            return BindingMode(
                mode="orchestrated",
                workflow_definition_id=definition.id,
                workflow_version_id=definition.active_version_id,
            )

        if not has_simple_agent:
            return BindingMode(
                mode="unbound",
                reason="Workflow is bound but has no active published version.",
            )

    if has_simple_agent:
        return BindingMode(mode="simple")

    return BindingMode(
        mode="unbound",
        reason="Bind a published agent or an active workflow.",
    )

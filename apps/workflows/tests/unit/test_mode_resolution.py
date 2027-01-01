"""Dual-mode binding resolution."""

import uuid

import pytest

from apps.workflows.models import WorkflowDefinition, WorkflowDefinitionVersion
from apps.workflows.services.binding.mode import resolve_workflow_bind


@pytest.mark.django_db
def test_simple_path_when_no_workflow(organisation):
    result = resolve_workflow_bind(
        organisation_id=organisation.id,
        workflow_definition_id=None,
        has_simple_agent=True,
    )
    assert result.mode == "simple"


@pytest.mark.django_db
def test_unbound_when_nothing_configured(organisation):
    result = resolve_workflow_bind(
        organisation_id=organisation.id,
        workflow_definition_id=None,
        has_simple_agent=False,
    )
    assert result.mode == "unbound"


@pytest.mark.django_db
def test_orchestrated_when_published_workflow_bound(organisation):
    definition = WorkflowDefinition.objects.create(
        organisation=organisation,
        name="Inbound journey",
        status=WorkflowDefinition.Status.ACTIVE,
        draft_json={"schema_version": 1, "nodes": [], "edges": []},
    )

    version = WorkflowDefinitionVersion.objects.create(
        definition=definition,
        version_int=1,
        dag_json={"schema_version": 1, "nodes": [], "edges": []},
        published_at=definition.created_at,
    )

    definition.active_version = version
    definition.save(update_fields=["active_version"])

    result = resolve_workflow_bind(
        organisation_id=organisation.id,
        workflow_definition_id=definition.id,
        has_simple_agent=True,
    )

    assert result.mode == "orchestrated"
    assert result.workflow_version_id == version.id


@pytest.mark.django_db
def test_falls_back_to_simple_when_bound_workflow_unpublished(organisation):
    definition = WorkflowDefinition.objects.create(
        organisation=organisation,
        name="Draft only",
        status=WorkflowDefinition.Status.DRAFT,
        draft_json={"schema_version": 1, "nodes": [], "edges": []},
    )

    result = resolve_workflow_bind(
        organisation_id=organisation.id,
        workflow_definition_id=definition.id,
        has_simple_agent=True,
    )

    assert result.mode == "simple"


@pytest.mark.django_db
def test_unknown_workflow_id_with_agent_stays_simple(organisation):
    result = resolve_workflow_bind(
        organisation_id=organisation.id,
        workflow_definition_id=uuid.uuid4(),
        has_simple_agent=True,
    )
    assert result.mode == "simple"

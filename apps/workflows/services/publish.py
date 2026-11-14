"""Drafts stay mutable. Publish freezes a copy the interpreter will walk."""

from __future__ import annotations

from django.utils import timezone

from apps.common.db import atomic_core
from apps.common.exceptions import NotFoundError, ValidationError
from apps.workflows.models import (
    WorkflowDefinition,
    WorkflowDefinitionVersion,
    WorkflowTriggerBinding,
)
from apps.workflows.services.graph import blocking, issues_for


async def list_definitions(*, organisation_id) -> list[WorkflowDefinition]:
    return [
        row
        async for row in WorkflowDefinition.objects.filter(
            organisation_id=organisation_id
        )
        .select_related("active_version")
        .prefetch_related("triggers")
        .order_by("-updated_at")
    ]


async def create_definition(*, organisation_id, name: str, channel_scope: str):
    cleaned = (name or "").strip()
    if not cleaned:
        raise ValidationError("Workflow name is required.")
    return await WorkflowDefinition.objects.acreate(
        organisation_id=organisation_id,
        name=cleaned[:160],
        channel_scope=(channel_scope or "any")[:32] or "any",
        draft_json={"schema_version": 1, "nodes": [], "edges": []},
    )


async def load_definition(*, organisation_id, definition_id) -> WorkflowDefinition:
    row = await (
        WorkflowDefinition.objects.filter(
            pk=definition_id,
            organisation_id=organisation_id,
        )
        .select_related("active_version")
        .prefetch_related("triggers")
        .afirst()
    )
    if row is None:
        raise NotFoundError("Workflow not found.")
    return row


async def save_draft(
    *, organisation_id, definition_id, document: dict
) -> WorkflowDefinition:
    if not isinstance(document, dict):
        raise ValidationError("Workflow document must be an object.")
    nodes = document.get("nodes")
    edges = document.get("edges")
    if not isinstance(nodes, list) or not isinstance(edges, list):
        raise ValidationError("Workflow needs nodes and edges.")
    definition = await load_definition(
        organisation_id=organisation_id,
        definition_id=definition_id,
    )
    definition.draft_json = {
        "schema_version": 1,
        "nodes": nodes,
        "edges": edges,
    }
    await definition.asave(update_fields=["draft_json", "updated_at"])
    return definition


async def validate_draft(*, organisation_id, definition_id) -> dict:
    definition = await load_definition(
        organisation_id=organisation_id,
        definition_id=definition_id,
    )
    issues = issues_for(definition.draft_json or {})
    return {"ok": not blocking(issues), "issues": issues}


@atomic_core
def publish_definition(*, organisation_id, definition_id, user_id) -> dict:
    definition = (
        WorkflowDefinition.objects.select_for_update()
        .filter(pk=definition_id, organisation_id=organisation_id)
        .first()
    )
    if definition is None:
        raise NotFoundError("Workflow not found.")
    document = definition.draft_json or {}
    issues = issues_for(document)
    errors = blocking(issues)
    if errors:
        return {"ok": False, "issues": issues}
    previous = (
        definition.versions.order_by("-version_int")
        .values_list("version_int", flat=True)
        .first()
    )
    version = WorkflowDefinitionVersion.objects.create(
        definition=definition,
        version_int=(previous or 0) + 1,
        dag_json={
            "schema_version": 1,
            "nodes": document.get("nodes") or [],
            "edges": document.get("edges") or [],
        },
        expression_schema_ver=1,
        published_at=timezone.now(),
        published_by_id=user_id,
    )
    trigger = _trigger_node(version.dag_json)
    config = (trigger.get("data") or {}).get("config") or {}
    WorkflowTriggerBinding.objects.filter(definition=definition).delete()
    WorkflowTriggerBinding.objects.create(
        organisation_id=organisation_id,
        definition=definition,
        event_type=str(config.get("event") or "").strip()[:100],
        filter_expr=str(config.get("filter") or ""),
    )
    definition.status = WorkflowDefinition.Status.ACTIVE
    definition.active_version = version
    definition.save(update_fields=["status", "active_version", "updated_at"])
    return {
        "ok": True,
        "issues": issues,
        "version": version.version_int,
        "id": str(definition.id),
    }


def _trigger_node(document: dict) -> dict:
    for node in document.get("nodes") or []:
        data = node.get("data") or {}
        if data.get("kind") == "trigger":
            return node
    raise ValidationError("Workflow needs a single trigger node.")

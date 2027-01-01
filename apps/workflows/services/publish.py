"""Drafts stay mutable. Publish freezes a copy the interpreter will walk."""

import logging

from django.utils import timezone

from apps.audit.models import AuditEvent, record_audit_event
from apps.common.db import atomic_core
from apps.common.exceptions import (
    InvalidTransitionError,
    NotFoundError,
    ValidationError,
)
from apps.workflows.models import (
    WorkflowDefinition,
    WorkflowDefinitionVersion,
    WorkflowTriggerBinding,
)
from apps.workflows.services.checks.explain import explain
from apps.workflows.services.checks.graph import blocking, issues_for
from apps.workflows.services.checks.references import reference_issues

logger = logging.getLogger(__name__)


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


async def create_definition(
    *, organisation_id, name: str, channel_scope: str, draft: dict | None = None
):
    """Create the draft in one step, optionally seeded from a template (DAG-26)."""

    cleaned = (name or "").strip()
    if not cleaned:
        raise ValidationError("Workflow name is required.")

    document = _clean_document(draft) if draft else _EMPTY
    return await WorkflowDefinition.objects.acreate(
        organisation_id=organisation_id,
        name=cleaned[:160],
        channel_scope=(channel_scope or "any")[:32] or "any",
        draft_json=document,
    )


_EMPTY = {"schema_version": 1, "nodes": [], "edges": []}


def _clean_document(document) -> dict:
    if not isinstance(document, dict):
        raise ValidationError("Workflow document must be an object.")

    nodes = document.get("nodes")
    edges = document.get("edges")
    if not isinstance(nodes, list) or not isinstance(edges, list):
        raise ValidationError("Workflow needs nodes and edges.")

    return {"schema_version": 1, "nodes": nodes, "edges": edges}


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
    cleaned = _clean_document(document)
    definition = await load_definition(
        organisation_id=organisation_id,
        definition_id=definition_id,
    )
    if definition.active_version_id and not definition.draft_open:
        # DAG-30: a published graph is never edited in place.
        raise InvalidTransitionError(
            "This workflow is live. Create a draft from the live version first."
        )

    definition.draft_json = cleaned
    await definition.asave(update_fields=["draft_json", "updated_at"])

    return definition


async def list_versions(*, organisation_id, definition_id) -> list:
    definition = await load_definition(
        organisation_id=organisation_id, definition_id=definition_id
    )
    return [
        row
        async for row in definition.versions.select_related("published_by").order_by(
            "-version_int"
        )
    ]


async def load_version(*, organisation_id, definition_id, version: int):
    definition = await load_definition(
        organisation_id=organisation_id, definition_id=definition_id
    )
    row = (
        await definition.versions.select_related("published_by")
        .filter(version_int=version)
        .afirst()
    )
    if row is None:
        raise NotFoundError("Workflow version not found.")

    return row


@atomic_core
def create_draft_from_version(
    *, organisation_id, definition_id, version: int, user_id=None
) -> WorkflowDefinition:
    """The explicit path to change a published graph (DAG-30/31)."""

    definition = (
        WorkflowDefinition.objects.select_for_update()
        .filter(pk=definition_id, organisation_id=organisation_id)
        .first()
    )
    if definition is None:
        raise NotFoundError("Workflow not found.")

    source = definition.versions.filter(version_int=version).first()
    if source is None:
        raise NotFoundError("Workflow version not found.")

    definition.draft_json = _clean_document(source.dag_json or _EMPTY)
    definition.draft_open = True
    definition.draft_from_version = source.version_int
    definition.save(
        update_fields=["draft_json", "draft_open", "draft_from_version", "updated_at"]
    )

    record_audit_event(
        organisation=definition.organisation,
        actor_type=AuditEvent.ActorType.USER,
        actor_id=str(user_id or ""),
        action="workflow.draft_created",
        resource_type="workflow_definition",
        resource_id=str(definition.id),
        metadata={"from_version": source.version_int, "name": definition.name},
    )

    return definition


async def validate_draft(*, organisation_id, definition_id) -> dict:
    definition = await load_definition(
        organisation_id=organisation_id,
        definition_id=definition_id,
    )
    return await _verdict(organisation_id, definition.draft_json or {})


async def check_unsaved(*, organisation_id, definition_id, document: dict) -> dict:
    """Check a drawing the person is still editing, without saving it."""

    await load_definition(organisation_id=organisation_id, definition_id=definition_id)
    return await _verdict(organisation_id, document)


async def _verdict(organisation_id, document: dict) -> dict:
    issues = await check_document(organisation_id=organisation_id, document=document)
    return {"ok": not blocking(issues), "issues": issues}


async def check_document(*, organisation_id, document: dict) -> list[dict]:
    """What is wrong with the drawing, then with what it points at, explained."""

    found = await reference_issues(organisation_id=organisation_id, document=document)
    issues = issues_for(document)

    if found:
        issues = [item for item in issues if item["severity"] != "info"]

    return await explain(
        organisation_id=organisation_id, document=document, issues=issues + found
    )


async def publish_definition(*, organisation_id, definition_id, user_id) -> dict:
    definition = await load_definition(
        organisation_id=organisation_id, definition_id=definition_id
    )
    document = definition.draft_json or {}
    return await _publish(
        organisation_id=organisation_id,
        definition_id=definition_id,
        user_id=user_id,
        checked=document,
        issues=await check_document(organisation_id=organisation_id, document=document),
    )


@atomic_core
def _publish(
    *, organisation_id, definition_id, user_id, checked: dict, issues: list[dict]
) -> dict:
    """Freeze the draft that was just checked."""

    definition = (
        WorkflowDefinition.objects.select_for_update()
        .filter(pk=definition_id, organisation_id=organisation_id)
        .first()
    )
    if definition is None:
        raise NotFoundError("Workflow not found.")

    document = definition.draft_json or {}
    if document != checked:
        raise InvalidTransitionError(
            "This workflow changed while it was being published. Try again."
        )

    errors = blocking(issues)
    if errors:
        logger.info(
            "workflow publish refused definition=%s errors=%s",
            definition.id,
            len(errors),
        )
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
    definition.active_version_id = version.id
    definition.draft_open = False
    definition.draft_from_version = None
    definition.save(
        update_fields=[
            "status",
            "active_version",
            "draft_open",
            "draft_from_version",
            "updated_at",
        ]
    )

    # DAG-42: who published which version.
    record_audit_event(
        organisation=definition.organisation,
        actor_type=AuditEvent.ActorType.USER,
        actor_id=str(user_id or ""),
        action="workflow.published",
        resource_type="workflow_definition",
        resource_id=str(definition.id),
        metadata={
            "version": version.version_int,
            "name": definition.name,
            "nodes": len(version.dag_json.get("nodes") or []),
            "warnings": len([i for i in issues if i["severity"] == "warning"]),
        },
    )

    logger.info(
        "workflow published definition=%s version=%s",
        definition.id,
        version.version_int,
    )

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

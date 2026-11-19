"""Small helpers for workflow HTTP views."""

from typing import Any

from apps.workflows.models import WorkflowDefinition, WorkflowRun


async def definition_body(row: WorkflowDefinition) -> dict[str, Any]:
    bindings = [binding async for binding in row.triggers.all()]
    trigger = bindings[0].event_type if bindings else ""
    active = row.active_version
    version = active.version_int if active is not None else None
    return {
        "id": str(row.id),
        "name": row.name,
        "status": row.status,
        "channel_scope": row.channel_scope,
        "draft": row.draft_json or {"schema_version": 1, "nodes": [], "edges": []},
        "published_version": version,
        "trigger": trigger,
        "updated_at": row.updated_at.isoformat(),
    }


async def run_body(row: WorkflowRun, *, detail: bool = False) -> dict[str, Any]:
    snapshot = row.snapshot or {"node_id": None, "phase": row.status}
    body: dict[str, Any] = {
        "id": str(row.id),
        "definition_id": str(row.definition_id),
        "status": row.status,
        "version": row.dag_version.version_int,
        "version_id": str(row.dag_version_id),
        "node_id": snapshot.get("node_id"),
        "phase": snapshot.get("phase") or row.status,
        "snapshot": snapshot,
        "created_at": row.created_at.isoformat(),
    }
    if detail:
        body["nodes"] = [
            {
                "node_id": item.node_id,
                "status": item.status,
                "output": item.output_summary,
                "error": item.error,
            }
            async for item in row.nodes.all()
        ]
        body["state"] = row.state_json or {}
    return body

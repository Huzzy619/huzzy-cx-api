"""Workflow tools (AK13): the organisation's workflows and what each one does,
step by step. Kora reads these before it changes a workflow."""

from uuid import UUID

from pydantic import BaseModel, Field

from apps.assistant.tools.registry import assistant_tool
from apps.assistant.tools.spec import NoArgs, ToolContext
from apps.common.permissions import Permission
from apps.workflows.services import publish

VIEWS = "apps.workflows.views"


@assistant_tool(
    name="list_workflows",
    domain="workflows",
    label="Looking up workflows",
    description=(
        "The organisation's workflows: name, channels, whether it is live, "
        "and whether a draft is waiting to be published."
    ),
    permission=Permission.WORKFLOWS_READ,
    examples=(
        "Which workflows do we have?",
        "Is the support workflow live?",
        "List our call flows",
    ),
    mirrors=f"{VIEWS}.get_definitions",
)
async def list_workflows(ctx: ToolContext, args: NoArgs) -> dict:
    rows = await publish.list_definitions(organisation_id=ctx.organisation_id)
    return {
        "items": [
            {
                "id": str(row.id),
                "name": row.name,
                "channels": row.channel_scope,
                "live_version": (
                    row.active_version.version_int if row.active_version else None
                ),
                "draft_waiting": bool(row.draft_open or not row.active_version_id),
                "link": f"/app/designer/workflows/{row.id}",
            }
            for row in rows[:50]
        ]
    }


class WorkflowArgs(BaseModel):
    workflow_id: UUID = Field(description="From list_workflows.")


@assistant_tool(
    name="get_workflow",
    domain="workflows",
    label="Reading the workflow",
    description=(
        "A workflow's steps (key, kind, label, config) and the links between "
        "them, from its draft if one is open, else its live version. A draft "
        "also lists its problems, as the page shows them: what is wrong, what "
        "it means for customers and how to fix it. Use the keys to change it."
    ),
    permission=Permission.WORKFLOWS_READ,
    args_model=WorkflowArgs,
    examples=(
        "What does the support workflow do?",
        "Walk me through the billing call flow",
        "What's stopping this workflow from being published?",
    ),
    mirrors=f"{VIEWS}.get_definition",
)
async def get_workflow(ctx: ToolContext, args: WorkflowArgs) -> dict:
    """A workflow's steps, from the open draft or else from what is live.

    Only a draft is checked for problems. A live version already passed.
    """

    row = await publish.load_definition(
        organisation_id=ctx.organisation_id, definition_id=args.workflow_id
    )
    live = row.active_version if not row.draft_open else None
    document = (live.dag_json if live else row.draft_json) or {}
    found = (
        []
        if live
        else await publish.check_document(
            organisation_id=ctx.organisation_id, document=document
        )
    )

    return {
        "name": row.name,
        "from": "live version" if live else "draft",
        "steps": [
            {
                "key": node.get("id"),
                "kind": (node.get("data") or {}).get("kind"),
                "label": (node.get("data") or {}).get("label"),
                "config": (node.get("data") or {}).get("config") or {},
            }
            for node in document.get("nodes") or []
        ],
        "links": [
            {
                "source": edge.get("source"),
                "target": edge.get("target"),
                "label": edge.get("label") or "",
            }
            for edge in document.get("edges") or []
        ],
        "problems": [
            {
                "step": item.get("node_id"),
                "stops_publishing": item["severity"] == "error",
                "problem": item["title"],
                "means": item["detail"],
                "fix": item["fix"],
            }
            for item in found
            if item["severity"] != "info"
        ],
        "link": f"/app/designer/workflows/{row.id}",
    }

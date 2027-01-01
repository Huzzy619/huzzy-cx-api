"""S12: the published canvas is immutable, and one run posts a tool once."""

from unittest.mock import AsyncMock, patch

import pytest
from asgiref.sync import async_to_sync
from django.test import override_settings

from apps.actions.models import ActionRequest, ExecutionAttempt
from apps.integrations.models import IntegrationSource, ToolDefinition
from apps.workflows.models import (
    WorkflowDefinition,
    WorkflowDefinitionVersion,
    WorkflowRun,
    WorkflowTriggerBinding,
)
from apps.workflows.services.execution.nodes import apply_node
from apps.workflows.services.execution.runs import create_run, start_bound_runs
from apps.workflows.services.execution.starter import start_dag_workflow
from apps.workflows.services.expressions import ExprError, compile_expression, evaluate
from apps.workflows.services.publish import (
    create_draft_from_version,
    publish_definition,
    save_draft,
)
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient
from testkit.tokens import aissue_hs256_token
from workers.outbox_tasks import _on_workflow_triggers

pytestmark = pytest.mark.integration

SECRET = "s12-canvas-workflow-secret-32b"


def _node(node_id, kind, **config):
    return {
        "id": node_id,
        "type": "cx",
        "position": {"x": 10, "y": 20},
        "data": {
            "kind": kind,
            "label": kind,
            "config": {key: str(value) for key, value in config.items()},
        },
    }


def _edge(edge_id, source, target, label=""):
    edge = {"id": edge_id, "source": source, "target": target}

    if label:
        edge["label"] = label

    return edge


def _graph(nodes, edges):
    return {"schema_version": 1, "nodes": nodes, "edges": edges}


def _line():
    return [
        _node("trigger", "trigger", event="interaction.completed"),
        _node("end", "end", outcome="done"),
    ], [_edge("e1", "trigger", "end")]


async def _definition(organisation, name="Payment date"):
    return await WorkflowDefinition.objects.acreate(
        organisation=organisation,
        name=name,
        draft_json={"schema_version": 1, "nodes": [], "edges": []},
    )


def test_expression_accepts_a_state_comparison():
    compile_expression("state.amount <= 10000")
    assert evaluate("state.amount <= 10000", {"amount": 10000}) is True
    assert evaluate("state.amount <= 10000", {"amount": 10000.01}) is False


@pytest.mark.parametrize(
    "source",
    ['__import__("os")', "state.__class__ == null", "len(state.amount)"],
)
def test_expression_rejects_escapes_and_calls(source):
    with pytest.raises(ExprError):
        compile_expression(source)


async def test_publish_freezes_the_canvas_and_keeps_the_inflight_version(
    db, organisation
):
    definition = await _definition(organisation)
    nodes, edges = _line()
    nodes[1]["data"]["config"]["outcome"] = "first"
    await save_draft(
        organisation_id=organisation.id,
        definition_id=definition.id,
        document=_graph(nodes, edges),
    )

    first = await publish_definition(
        organisation_id=organisation.id,
        definition_id=definition.id,
        user_id=None,
    )

    assert first["ok"] is True
    run = await create_run(
        organisation_id=organisation.id,
        definition_id=definition.id,
    )
    nodes[1]["data"]["config"]["outcome"] = "second"
    # S20: a published graph is changed through an explicit draft (DAG-30).
    await create_draft_from_version(
        organisation_id=organisation.id, definition_id=definition.id, version=1
    )

    await save_draft(
        organisation_id=organisation.id,
        definition_id=definition.id,
        document=_graph(nodes, edges),
    )

    second = await publish_definition(
        organisation_id=organisation.id,
        definition_id=definition.id,
        user_id=None,
    )

    assert second["version"] == 2

    stored = [
        row
        async for row in WorkflowDefinitionVersion.objects.filter(
            definition=definition
        ).order_by("version_int")
    ]

    assert stored[0].dag_json["nodes"][1]["data"]["config"]["outcome"] == "first"
    assert stored[1].dag_json["nodes"][1]["data"]["config"]["outcome"] == "second"
    await run.arefresh_from_db()
    assert run.dag_version_id == stored[0].id


async def test_bad_expression_is_refused_at_publish(db, organisation):
    definition = await _definition(organisation)

    nodes = [
        _node("trigger", "trigger", event="interaction.completed"),
        _node("check", "condition", expression='__import__("os")'),
        _node("end", "end", outcome="done"),
    ]

    edges = [
        _edge("e1", "trigger", "check"),
        _edge("e2", "check", "end", "true"),
        _edge("e3", "check", "end", "false"),
    ]

    await save_draft(
        organisation_id=organisation.id,
        definition_id=definition.id,
        document=_graph(nodes, edges),
    )

    result = await publish_definition(
        organisation_id=organisation.id,
        definition_id=definition.id,
        user_id=None,
    )

    assert result["ok"] is False
    messages = " ".join(item["message"].lower() for item in result["issues"])
    assert "attribute" in messages or "escape" in messages or "import" in messages
    assert (
        await WorkflowDefinitionVersion.objects.filter(definition=definition).acount()
        == 0
    )


async def test_action_node_calls_the_tool_once(db, organisation, interaction):
    interaction.customer_verified = True
    await interaction.asave(update_fields=["customer_verified"])

    source = await IntegrationSource.objects.acreate(
        organisation=organisation,
        name="ledger",
        source_type=IntegrationSource.SourceType.OPENAPI,
        base_url="http://mockoon:3001",
        status=IntegrationSource.Status.CONNECTED,
    )

    await ToolDefinition.objects.acreate(
        organisation=organisation,
        source=source,
        name="get_balance",
        http_method="GET",
        http_path="/balance",
        action_tier=ToolDefinition.ActionTier.READ,
        status=ToolDefinition.Status.ENABLED,
    )

    definition = await _definition(organisation)

    nodes = [
        _node("trigger", "trigger", event="interaction.completed"),
        _node("act", "action", operation="get_balance"),
        _node("end", "end", outcome="done"),
    ]

    edges = [_edge("e1", "trigger", "act"), _edge("e2", "act", "end")]
    await save_draft(
        organisation_id=organisation.id,
        definition_id=definition.id,
        document=_graph(nodes, edges),
    )

    await publish_definition(
        organisation_id=organisation.id,
        definition_id=definition.id,
        user_id=None,
    )

    run = await create_run(
        organisation_id=organisation.id,
        definition_id=definition.id,
        interaction_id=interaction.id,
    )

    with patch(
        "apps.integrations.services.tools.execute.call_openapi",
        new_callable=AsyncMock,
        return_value=(200, {"balance": "10"}),
    ) as posted:
        first = await apply_node(
            run_id=run.id,
            organisation_id=organisation.id,
            node=nodes[1],
            state={"interaction_id": str(interaction.id)},
            phase="execute",
        )
        second = await apply_node(
            run_id=run.id,
            organisation_id=organisation.id,
            node=nodes[1],
            state={"interaction_id": str(interaction.id)},
            phase="execute",
        )

    assert posted.call_count == 1
    assert first["output"]["ok"] is True
    assert second["output"]["result"]["balance"] == "10"


async def test_approval_open_does_not_post_the_ledger(db, organisation, interaction):
    interaction.customer_verified = True
    await interaction.asave(update_fields=["customer_verified"])
    definition = await _definition(organisation)
    nodes, edges = _line()
    await save_draft(
        organisation_id=organisation.id,
        definition_id=definition.id,
        document=_graph(nodes, edges),
    )

    await publish_definition(
        organisation_id=organisation.id,
        definition_id=definition.id,
        user_id=None,
    )

    run = await create_run(
        organisation_id=organisation.id,
        definition_id=definition.id,
        interaction_id=interaction.id,
    )

    node = _node("approve", "approval", action="refund", amount="1000")

    with patch("apps.actions.services.ledger.execute_action") as posted:
        opened = await apply_node(
            run_id=run.id,
            organisation_id=organisation.id,
            node=node,
            state={"interaction_id": str(interaction.id)},
            phase="execute",
        )
        again = await apply_node(
            run_id=run.id,
            organisation_id=organisation.id,
            node=node,
            state={"interaction_id": str(interaction.id)},
            phase="execute",
        )

    posted.assert_not_called()
    assert opened["output"]["request_id"]
    assert again["output"]["replayed"] is True
    assert await ActionRequest.objects.filter(workflow_run_id=run.id).acount() == 1
    assert await ExecutionAttempt.objects.acount() == 0


async def test_requested_event_does_not_start_another_run(db, organisation):
    assert (
        await start_bound_runs(
            {
                "event_type": "workflow_run.requested",
                "organisation_id": str(organisation.id),
                "payload": {},
            }
        )
        == 0
    )


@override_settings(TEMPORAL_WORKFLOWS="celery")
async def test_celery_flag_does_not_open_a_temporal_client(db, organisation):
    with patch("temporalio.client.Client") as client:
        result = await start_dag_workflow(
            run_id="00000000-0000-0000-0000-000000000009",
            organisation_id=organisation.id,
            correlation_id="",
        )

    assert result == "skipped"
    client.connect.assert_not_called()


@override_settings(
    AUTH_JWT_SECRET=SECRET,
    AUTH_TOKEN_SECRET=SECRET,
    AUTH_JWT_ALGORITHM="HS256",
)
async def test_other_organisation_cannot_read_or_publish(db, organisation):
    definition = await _definition(organisation)
    other = await factories.OrganisationFactory.create()
    outsider = await factories.MembershipFactory.create(organisation=other)
    token = await aissue_hs256_token(
        subject=str(outsider.user_id),
        organisation_id=str(other.id),
        secret=SECRET,
    )

    client = AuthenticatedTestAsyncClient()
    path = f"/api/v1/{organisation.id}/workflows/definitions/{definition.id}"
    listed = await client.get(path, token=token)
    published = await client.post(f"{path}/publish", token=token)
    assert listed.status_code == 404
    assert published.status_code == 404
    assert await WorkflowRun.objects.acount() == 0


def test_outbox_trigger_creates_one_run_per_binding(db, organisation):
    definition = async_to_sync(_definition)(organisation)
    nodes, edges = _line()
    async_to_sync(save_draft)(
        organisation_id=organisation.id,
        definition_id=definition.id,
        document=_graph(nodes, edges),
    )

    async_to_sync(publish_definition)(
        organisation_id=organisation.id,
        definition_id=definition.id,
        user_id=None,
    )

    # Publishing binds the trigger node's event to this definition.
    assert WorkflowTriggerBinding.objects.filter(definition=definition).count() == 1

    _on_workflow_triggers(
        {
            "event_type": "interaction.completed",
            "organisation_id": str(organisation.id),
            "payload": {},
        }
    )

    assert WorkflowRun.objects.filter(definition=definition).count() == 1

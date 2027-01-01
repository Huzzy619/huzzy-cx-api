"""S20: draft vs published, versions, publish audit, run path, branch labels."""

from datetime import timedelta
from urllib.parse import urlencode

import pytest
from django.test import override_settings
from django.utils import timezone

from apps.audit.models import AuditEvent
from apps.workflows.models import (
    WorkflowDefinition,
    WorkflowRun,
    WorkflowRunNode,
)
from apps.workflows.services.checks.graph import issues_for
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient
from testkit.tokens import aissue_hs256_token

pytestmark = pytest.mark.integration

SECRET = "s20-canvas-workflow-secret-32bytes"
AUTH = {
    "AUTH_JWT_SECRET": SECRET,
    "AUTH_TOKEN_SECRET": SECRET,
    "AUTH_JWT_ALGORITHM": "HS256",
}


def _node(node_id, kind, label=None, **config):
    return {
        "id": node_id,
        "type": "cx",
        "position": {"x": 10, "y": 20},
        "data": {
            "kind": kind,
            "label": label or kind,
            "config": {key: str(value) for key, value in config.items()},
        },
    }


def _edge(edge_id, source, target, label=""):
    edge = {"id": edge_id, "source": source, "target": target}

    if label:
        edge["label"] = label

    return edge


def _line(outcome="done"):
    return {
        "schema_version": 1,
        "nodes": [
            _node("trigger", "trigger", event="interaction.completed"),
            _node("end", "end", outcome=outcome),
        ],
        "edges": [_edge("e1", "trigger", "end")],
    }


async def _client(organisation, role="owner"):
    member = await factories.MembershipFactory.create(
        organisation=organisation, role=role
    )
    token = await aissue_hs256_token(
        subject=str(member.user_id),
        organisation_id=str(organisation.id),
        secret=SECRET,
    )
    return AuthenticatedTestAsyncClient(), token, member


def _base(organisation):
    return f"/api/v1/{organisation.id}/workflows"


def test_unlabelled_condition_branch_is_an_error():
    document = {
        "schema_version": 1,
        "nodes": [
            _node("t", "trigger", event="interaction.completed"),
            _node("c", "condition", "Big refund", expression="state.amount > 10"),
            _node("a", "end", outcome="a"),
            _node("b", "end", outcome="b"),
        ],
        "edges": [
            _edge("e1", "t", "c"),
            _edge("e2", "c", "a", "true"),
            _edge("e3", "c", "b"),
        ],
    }

    errors = [i for i in issues_for(document) if i["severity"] == "error"]
    assert any("Big refund" in i["message"] and "label" in i["message"] for i in errors)
    document["edges"][2]["label"] = "false"
    assert not [i for i in issues_for(document) if i["severity"] == "error"]


@override_settings(**AUTH)
async def test_create_with_template_draft_then_publish_closes_the_draft(
    db, organisation
):
    client, token, member = await _client(organisation)
    created = await client.post(
        f"{_base(organisation)}/definitions",
        json={"name": "Refunds", "channel_scope": "any", "draft": _line()},
        token=token,
    )

    assert created.status_code == 200
    body = created.json()
    assert len(body["draft"]["nodes"]) == 2
    assert body["has_open_draft"] is True
    path = f"{_base(organisation)}/definitions/{body['id']}"

    published = await client.post(f"{path}/publish", token=token)
    assert published.json()["ok"] is True
    row = (await client.get(path, token=token)).json()
    assert row["published_version"] == 1
    assert row["has_open_draft"] is False

    # Editing a published graph without a draft is refused (DAG-30).
    refused = await client.put(f"{path}/draft", json=_line("x"), token=token)
    assert refused.status_code == 409

    audit = await AuditEvent.objects.filter(
        organisation=organisation, action="workflow.published"
    ).afirst()
    assert audit is not None
    assert audit.actor_id == str(member.user_id)
    assert audit.metadata["version"] == 1


@override_settings(**AUTH)
async def test_draft_from_version_and_version_document(db, organisation):
    client, token, _ = await _client(organisation)
    created = (
        await client.post(
            f"{_base(organisation)}/definitions",
            json={"name": "Refunds", "draft": _line("first")},
            token=token,
        )
    ).json()

    path = f"{_base(organisation)}/definitions/{created['id']}"
    await client.post(f"{path}/publish", token=token)

    version = await client.get(f"{path}/versions/1", token=token)
    assert version.status_code == 200
    assert version.json()["version"] == 1
    assert version.json()["document"]["nodes"][1]["data"]["config"]["outcome"] == (
        "first"
    )
    assert (await client.get(f"{path}/versions/9", token=token)).status_code == 404

    listed = await client.get(f"{path}/versions", token=token)
    assert [item["version"] for item in listed.json()] == [1]

    drafted = await client.post(
        f"{path}/drafts?{urlencode({'from_version': 1})}", token=token
    )
    assert drafted.status_code == 200
    assert drafted.json()["has_open_draft"] is True
    assert drafted.json()["draft_from_version"] == 1
    saved = await client.put(f"{path}/draft", json=_line("second"), token=token)
    assert saved.status_code == 200


@override_settings(**AUTH)
async def test_agent_cannot_publish(db, organisation):
    definition = await WorkflowDefinition.objects.acreate(
        organisation=organisation, name="x", draft_json=_line()
    )
    client, token, _ = await _client(organisation, role="agent")
    response = await client.post(
        f"{_base(organisation)}/definitions/{definition.id}/publish", token=token
    )
    assert response.status_code == 403


@override_settings(**AUTH)
async def test_run_path_returns_version_graph_and_step_states(db, organisation):
    client, token, _ = await _client(organisation)
    created = (
        await client.post(
            f"{_base(organisation)}/definitions",
            json={"name": "Path", "draft": _line()},
            token=token,
        )
    ).json()

    path = f"{_base(organisation)}/definitions/{created['id']}"
    await client.post(f"{path}/publish", token=token)
    definition = await WorkflowDefinition.objects.select_related("active_version").aget(
        pk=created["id"]
    )
    run = await WorkflowRun.objects.acreate(
        organisation=organisation,
        definition=definition,
        dag_version=definition.active_version,
        temporal_workflow_id="x",
        status=WorkflowRun.Status.RUNNING,
        state_json={"interaction_id": "11111111-1111-1111-1111-111111111111"},
        snapshot={"node_id": "end", "phase": "waiting_agent"},
        correlation_id="22222222-2222-2222-2222-222222222222",
    )

    now = timezone.now()
    await WorkflowRunNode.objects.acreate(
        run=run,
        node_id="trigger",
        status="succeeded",
        started_at=now - timedelta(seconds=5),
        finished_at=now - timedelta(seconds=4),
    )

    await WorkflowRunNode.objects.acreate(
        run=run, node_id="end", status="running", started_at=now
    )
    response = await client.get(f"{path}/runs/{run.id}/path", token=token)
    assert response.status_code == 200
    body = response.json()
    assert body["version"] == 1
    assert len(body["document"]["nodes"]) == 2
    states = {step["node_id"]: step["state"] for step in body["steps"]}
    assert states == {"trigger": "succeeded", "end": "waiting"}
    assert body["interaction_id"] == "11111111-1111-1111-1111-111111111111"
    assert body["steps"][0]["started_at"]

    other = await factories.OrganisationFactory.create()
    outsider, outsider_token, _ = await _client(other)
    hidden = await outsider.get(
        f"/api/v1/{other.id}/workflows/definitions/{created['id']}/runs/{run.id}/path",
        token=outsider_token,
    )
    assert hidden.status_code == 404

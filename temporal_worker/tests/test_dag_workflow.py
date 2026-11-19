"""Canvas interpreter: tool once, approval signals, timer, and Jev fallback."""

import asyncio

from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from temporal_worker.dag.activities import execute_dag_node
from temporal_worker.dag.workflow import VisualDagInterpreterWorkflow


def _node(node_id, kind, **config):
    return {
        "id": node_id,
        "type": "cx",
        "position": {"x": 0, "y": 0},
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


def test_canvas_branches(monkeypatch):
    calls: list[str] = []

    async def _post(_path: str, body: dict) -> dict:
        kind = ((body.get("node") or {}).get("data") or {}).get("kind")
        phase = body.get("phase")
        calls.append(f"{body['run_id']}:{phase}:{kind}")
        config = ((body.get("node") or {}).get("data") or {}).get("config") or {}
        if kind == "jev":
            output = {"ok": True, "source": "jev_miss", "route": "continue"}
        elif kind == "action":
            output = {"ok": True, "status": "succeeded"}
        else:
            output = {
                "ok": True,
                "outcome": config.get("outcome") or "done",
                "value": True,
            }
        return {"ok": True, "output": output}

    monkeypatch.setattr("temporal_worker.dag.activities.activity_post", _post)
    asyncio.run(_run())
    action_executes = [
        item for item in calls if item.startswith("tool:") and ":execute:action" in item
    ]
    assert action_executes == ["tool:execute:action"]
    assert not any(
        item.startswith("reject:") and ":execute:action" in item for item in calls
    )


async def _until_waiting(handle, kind: str) -> None:
    for _ in range(40):
        status = await handle.query("get_run_status")
        if status.get("kind") == kind and status.get("phase") == "running":
            return
        await asyncio.sleep(0.05)
    raise AssertionError(f"workflow did not reach {kind}")


async def _run() -> None:
    tool = {
        "schema_version": 1,
        "nodes": [
            _node("trigger", "trigger", event="interaction.completed"),
            _node("act", "action", operation="get_balance"),
            _node("end", "end", outcome="done"),
        ],
        "edges": [_edge("e1", "trigger", "act"), _edge("e2", "act", "end")],
    }
    approval = {
        "schema_version": 1,
        "nodes": [
            _node("trigger", "trigger", event="interaction.completed"),
            _node("gate", "approval", action="refund", amount="1000"),
            _node("end", "end", outcome="done"),
            _node("stopped", "end", outcome="rejected"),
        ],
        "edges": [
            _edge("e1", "trigger", "gate"),
            _edge("e2", "gate", "end"),
            _edge("e3", "gate", "stopped", "rejected"),
        ],
    }
    timer = {
        "schema_version": 1,
        "nodes": [
            _node("trigger", "trigger", event="interaction.completed"),
            _node("wait", "timer", seconds="30"),
            _node("end", "end", outcome="done"),
        ],
        "edges": [_edge("e1", "trigger", "wait"), _edge("e2", "wait", "end")],
    }
    jev = {
        "schema_version": 1,
        "nodes": [
            _node("trigger", "trigger", event="interaction.completed"),
            _node("choice", "jev", prompt="help"),
            _node("kept", "end", outcome="continue"),
            _node("fallback", "end", outcome="fallback"),
        ],
        "edges": [
            _edge("e1", "trigger", "choice"),
            _edge("e2", "choice", "kept", "continue"),
            _edge("e3", "choice", "fallback", "fallback"),
        ],
    }
    async with (
        await WorkflowEnvironment.start_time_skipping() as env,
        Worker(
            env.client,
            task_queue="kora.workflows",
            workflows=[VisualDagInterpreterWorkflow],
            activities=[execute_dag_node],
        ),
    ):
        granted = await env.client.start_workflow(
            VisualDagInterpreterWorkflow.run,
            args=["approve", "org", "corr", approval, {}],
            id="dagrun:approve",
            task_queue="kora.workflows",
        )
        await _until_waiting(granted, "approval")
        await granted.signal("approval.granted", {"decision": "approved"})
        assert (await granted.result())["status"] == "succeeded"

        rejected = await env.client.start_workflow(
            VisualDagInterpreterWorkflow.run,
            args=["reject", "org", "corr", approval, {}],
            id="dagrun:reject",
            task_queue="kora.workflows",
        )
        await _until_waiting(rejected, "approval")
        await rejected.signal("approval.rejected", {"decision": "rejected"})
        assert (await rejected.result())["status"] == "rejected"

        ran = await env.client.start_workflow(
            VisualDagInterpreterWorkflow.run,
            args=["tool", "org", "corr", tool, {}],
            id="dagrun:tool",
            task_queue="kora.workflows",
        )
        assert (await ran.result())["node_id"] == "end"

        waited = await env.client.start_workflow(
            VisualDagInterpreterWorkflow.run,
            args=["timer", "org", "corr", timer, {}],
            id="dagrun:timer",
            task_queue="kora.workflows",
        )
        assert (await waited.result())["status"] == "succeeded"

        missed = await env.client.start_workflow(
            VisualDagInterpreterWorkflow.run,
            args=["jev", "org", "corr", jev, {}],
            id="dagrun:jev",
            task_queue="kora.workflows",
        )
        assert (await missed.result())["node_id"] == "fallback"

        agent = {
            "schema_version": 1,
            "nodes": [
                _node("trigger", "trigger", event="inbound.voice"),
                _node(
                    "talk",
                    "agent",
                    agent_version_id="00000000-0000-0000-0000-000000000001",
                    channel="voice",
                    exit_on="end_interaction,handoff,fallback",
                ),
                _node("done", "end", outcome="done"),
                _node("fallback", "end", outcome="fallback"),
            ],
            "edges": [
                _edge("e1", "trigger", "talk"),
                _edge("e2", "talk", "done", "end_interaction"),
                _edge("e3", "talk", "fallback", "fallback"),
            ],
        }
        agent_run = await env.client.start_workflow(
            VisualDagInterpreterWorkflow.run,
            args=["agent", "org", "corr", agent, {"interaction_id": "ix"}],
            id="dagrun:agent",
            task_queue="kora.workflows",
        )
        await _until_waiting(agent_run, "agent")
        await agent_run.signal(
            "agent.session.completed",
            {"exit_reason": "end_interaction", "state_patch": {"ok": True}},
        )
        assert (await agent_run.result())["node_id"] == "done"

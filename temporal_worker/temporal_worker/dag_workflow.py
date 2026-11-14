"""One interpreter for every tenant canvas. The graph is workflow input."""

from __future__ import annotations

from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy

with workflow.unsafe.imports_passed_through():
    from temporal_worker.dag_activities import execute_dag_node

_RETRY = RetryPolicy(maximum_attempts=3, initial_interval=timedelta(seconds=1))
_TIMEOUT = timedelta(seconds=30)
_MISS = frozenset({"disabled", "jev_miss", "jev_low_confidence"})


def _kind(node: dict) -> str:
    data = node.get("data") if isinstance(node.get("data"), dict) else {}
    return str(data.get("kind") or "")


def _config(node: dict) -> dict:
    data = node.get("data") if isinstance(node.get("data"), dict) else {}
    config = data.get("config")
    return config if isinstance(config, dict) else {}


def _entry(nodes: list[dict]) -> str | None:
    for node in nodes:
        if _kind(node) == "trigger":
            return str(node.get("id") or "")
    return None


def _next(edges: list[dict], source: str, label: str | None) -> str | None:
    outgoing = [edge for edge in edges if edge.get("source") == source]
    if label is not None:
        matched = [edge for edge in outgoing if str(edge.get("label") or "") == label]
        if matched:
            return matched[0].get("target")
        blank = [edge for edge in outgoing if not edge.get("label")]
        if blank:
            return blank[0].get("target")
        return None
    if len(outgoing) == 1:
        return outgoing[0].get("target")
    blank = [edge for edge in outgoing if not edge.get("label")]
    if blank:
        return blank[0].get("target")
    return outgoing[0].get("target") if outgoing else None


@workflow.defn(name="VisualDagInterpreterWorkflow")
class VisualDagInterpreterWorkflow:
    def __init__(self) -> None:
        self.stage = {"node_id": None, "phase": "init"}
        self.messages: list[dict] = []
        self._approval_token = 0
        self._decision_seq = -1
        self._decision = ""
        self._message_mark = 0

    @workflow.run
    async def run(
        self,
        run_id: str,
        organisation_id: str,
        correlation_id: str,
        dag: dict,
        initial_state: dict | None = None,
    ) -> dict:
        nodes = {
            str(node.get("id")): node
            for node in (dag.get("nodes") or [])
            if isinstance(node, dict) and node.get("id")
        }
        edges = [edge for edge in (dag.get("edges") or []) if isinstance(edge, dict)]
        state = dict(initial_state or {})
        state.setdefault("node", {})
        current = _entry(list(nodes.values()))
        steps = 0
        while current and steps < 100:
            steps += 1
            node = nodes.get(current)
            if node is None:
                break
            kind = _kind(node)
            self.stage = {"node_id": current, "phase": "running", "kind": kind}
            output, label = await self._step(
                run_id=run_id,
                organisation_id=organisation_id,
                correlation_id=correlation_id,
                node=node,
                state=state,
            )
            node_state = dict(state.get("node") or {})
            node_state[current] = output
            state["node"] = node_state
            if kind == "end":
                outcome = str(output.get("outcome") or "")
                status = "rejected" if outcome == "rejected" else "succeeded"
                await self._call(
                    run_id,
                    organisation_id,
                    correlation_id,
                    node,
                    state,
                    "finalize",
                    {"status": status, "outcome": outcome},
                )
                self.stage = {"node_id": current, "phase": status, "kind": kind}
                return {"status": status, "node_id": current}
            if label in {"rejected", "error", "fallback"}:
                nxt = _next(edges, current, label)
                if nxt is None and label == "rejected":
                    return await self._stop(
                        run_id,
                        organisation_id,
                        correlation_id,
                        node,
                        state,
                        "rejected",
                    )
                if nxt is None:
                    return await self._stop(
                        run_id,
                        organisation_id,
                        correlation_id,
                        node,
                        state,
                        "failed",
                    )
                current = nxt
                continue
            current = _next(edges, current, label)
        return await self._stop(
            run_id,
            organisation_id,
            correlation_id,
            {"id": current or "", "data": {"kind": "end", "config": {}}},
            state,
            "failed",
        )

    async def _step(self, *, run_id, organisation_id, correlation_id, node, state):
        kind = _kind(node)
        config = _config(node)
        if kind == "timer":
            seconds = _seconds(config.get("seconds"))
            await workflow.sleep(timedelta(seconds=seconds))
            output = {"ok": True, "slept": seconds}
            await self._call(
                run_id, organisation_id, correlation_id, node, state, "mirror", output
            )
            return output, None
        if kind == "question":
            self._message_mark = len(self.messages)
            output = await self._execute(
                run_id, organisation_id, correlation_id, node, state
            )
            try:
                await workflow.wait_condition(
                    self._message_ready,
                    timeout=timedelta(hours=24),
                )
            except TimeoutError:
                output = {**output, "answer": None, "timed_out": True}
            else:
                output = {**output, "answer": self.messages[-1]}
            await self._call(
                run_id, organisation_id, correlation_id, node, state, "mirror", output
            )
            return output, None
        if kind == "approval":
            self._approval_token += 1
            output = await self._execute(
                run_id, organisation_id, correlation_id, node, state
            )
            timed_out = False
            try:
                await workflow.wait_condition(
                    self._approval_ready,
                    timeout=timedelta(hours=24),
                )
            except TimeoutError:
                timed_out = True
            if timed_out or self._decision == "rejected":
                return output, "rejected"
            return output, None
        output = await self._execute(
            run_id, organisation_id, correlation_id, node, state
        )
        if kind == "condition":
            return output, "true" if output.get("value") else "false"
        if kind == "jev":
            source = str(output.get("source") or "")
            if source in _MISS:
                return output, "fallback"
            return output, str(output.get("route") or "fallback")
        if kind == "subgraph":
            return output, "fallback"
        if kind == "action" and output.get("error_code"):
            return output, "error"
        return output, None

    async def _execute(self, run_id, organisation_id, correlation_id, node, state):
        result = await self._call(
            run_id, organisation_id, correlation_id, node, state, "execute", {}
        )
        return result.get("output") or {}

    async def _call(
        self, run_id, organisation_id, correlation_id, node, state, phase, output
    ):
        return await workflow.execute_activity(
            execute_dag_node,
            {
                "run_id": run_id,
                "organisation_id": organisation_id,
                "correlation_id": correlation_id,
                "node": node,
                "state": state,
                "phase": phase,
                "output": output,
            },
            start_to_close_timeout=_TIMEOUT,
            retry_policy=_RETRY,
        )

    async def _stop(self, run_id, organisation_id, correlation_id, node, state, status):
        await self._call(
            run_id,
            organisation_id,
            correlation_id,
            node,
            state,
            "finalize",
            {"status": status},
        )
        self.stage = {
            "node_id": node.get("id"),
            "phase": status,
            "kind": _kind(node),
        }
        return {"status": status, "node_id": node.get("id")}

    @workflow.signal(name="approval.granted")
    async def approval_granted(self, payload: dict | None = None) -> None:
        self._decision = "approved"
        self._decision_seq = self._approval_token

    @workflow.signal(name="approval.rejected")
    async def approval_rejected(self, payload: dict | None = None) -> None:
        self._decision = "rejected"
        self._decision_seq = self._approval_token

    @workflow.signal(name="message.received")
    async def message_received(self, payload: dict | None = None) -> None:
        self.messages.append(payload or {})

    @workflow.query(name="get_run_status")
    def get_run_status(self) -> dict:
        return self.stage

    def _approval_ready(self) -> bool:
        return self._decision_seq == self._approval_token

    def _message_ready(self) -> bool:
        return len(self.messages) > self._message_mark


def _seconds(raw) -> int:
    try:
        return max(0, int(str(raw or "0")))
    except ValueError:
        return 0

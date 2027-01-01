"""One interpreter for every tenant canvas. The graph is workflow input."""

from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError

with workflow.unsafe.imports_passed_through():
    from temporal_worker.dag.activities import execute_dag_node

_RETRY = RetryPolicy(maximum_attempts=3, initial_interval=timedelta(seconds=1))
_TIMEOUT = timedelta(seconds=30)
# Closing the record matters more than speed: without it a run looks "Running" forever.
_FINALIZE_RETRY = RetryPolicy(
    maximum_attempts=20,
    initial_interval=timedelta(seconds=1),
    maximum_interval=timedelta(minutes=1),
)
# Paths for when a step did not work out. A step that worked never takes them.
_PROBLEM_LABELS = frozenset({"error", "fallback", "rejected"})
_MISS = frozenset({"disabled", "jev_miss", "jev_low_confidence"})


@workflow.defn(name="VisualDagInterpreterWorkflow")
class VisualDagInterpreterWorkflow:
    def __init__(self) -> None:
        self.stage = {"node_id": None, "phase": "init"}
        self.messages: list[dict] = []
        self._approval_token = 0
        self._decision_seq = -1
        self._decision = ""
        self._message_mark = 0
        self._agent_token = 0
        self._agent_seq = -1
        self._agent_exit = ""
        self._agent_patch: dict = {}
        self._honest = False
        self._seen_messages: set[str] = set()

    @workflow.run
    async def run(
        self,
        run_id: str,
        organisation_id: str,
        correlation_id: str,
        dag: dict,
        initial_state: dict | None = None,
    ) -> dict:
        """Walk a canvas workflow from its trigger to an end step.

        The drawing is passed in, so a run keeps the version it started with. Each
        output is saved under ``state['node'][step id]`` for later conditions. A run
        stops after 100 steps, in case the drawing loops.

        ``workflow.patched('honest-steps')`` keeps runs that began before that change
        on their old behaviour, because Temporal replays history and must make the same
        choices. Under the new rules a step that cannot continue ends the run as failed
        instead of quietly succeeding.
        """

        # Runs can wait a day, so ones already going finish by the rules they began with.
        self._honest = workflow.patched("honest-steps")

        nodes = {
            str(node.get("id")): node
            for node in (dag.get("nodes") or [])
            if isinstance(node, dict) and node.get("id")
        }

        edges = [edge for edge in (dag.get("edges") or []) if isinstance(edge, dict)]
        state = dict(initial_state or {})
        state.setdefault("node", {})
        # The message that started the run is delivered again by the outbox.
        first = str(state.get("message_id") or "")
        if first:
            self._seen_messages.add(first)
            self.messages = [m for m in self.messages if m.get("message_id") != first]

        current = self._entry(list(nodes.values()))
        steps = 0
        while current and steps < 100:
            steps += 1
            node = nodes.get(current)
            if node is None:
                break

            kind = self._kind(node)
            self.stage = {"node_id": current, "phase": "running", "kind": kind}

            try:
                output, label = await self._step(
                    run_id=run_id,
                    organisation_id=organisation_id,
                    correlation_id=correlation_id,
                    node=node,
                    state=state,
                )
            except ActivityError:
                if not self._honest:
                    raise
                return await self._stop(
                    run_id,
                    organisation_id,
                    correlation_id,
                    node,
                    state,
                    "failed",
                    error="step_unavailable",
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
                # "Declined" or a failed hand-over must not carry on as if it had worked.
                exact = self._honest and (
                    label == "rejected"
                    or (label == "error" and kind in {"human", "approval"})
                )

                if self._honest and kind == "action" and label == "error":
                    # Either problem line beats the unnamed "it worked" one.
                    label = self._problem_label(edges, current)

                nxt = self._next(edges, current, label, exact=exact)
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
                        error="no_next_step",
                    )

                current = nxt
                continue

            nxt = self._next(edges, current, label)
            if nxt is None and self._honest and not label:
                return await self._stop(
                    run_id,
                    organisation_id,
                    correlation_id,
                    node,
                    state,
                    "failed",
                    error="no_next_step",
                )

            if nxt is None and label and kind == "agent":
                nxt = self._next(edges, current, "fallback")

            if nxt is None and label:
                return await self._stop(
                    run_id,
                    organisation_id,
                    correlation_id,
                    node,
                    state,
                    "failed",
                    error="no_next_step",
                )

            current = nxt

        return await self._stop(
            run_id,
            organisation_id,
            correlation_id,
            {"id": current or "", "data": {"kind": "end", "config": {}}},
            state,
            "failed",
        )

    async def _step(self, *, run_id, organisation_id, correlation_id, node, state):
        kind = self._kind(node)
        if kind == "timer":
            return await self._step_timer(
                run_id, organisation_id, correlation_id, node, state
            )

        if kind == "question":
            return await self._step_question(
                run_id, organisation_id, correlation_id, node, state
            )

        if kind == "approval":
            return await self._step_approval(
                run_id, organisation_id, correlation_id, node, state
            )

        if kind == "agent":
            return await self._step_agent(
                run_id, organisation_id, correlation_id, node, state
            )

        return await self._step_execute(
            run_id, organisation_id, correlation_id, node, state, kind
        )

    async def _step_timer(self, run_id, organisation_id, correlation_id, node, state):
        config = self._config(node)
        seconds = self._seconds(config.get("seconds"))
        await workflow.sleep(timedelta(seconds=seconds))
        output = {"ok": True, "slept": seconds}
        await self._call(
            run_id, organisation_id, correlation_id, node, state, "mirror", output
        )

        return output, None

    async def _step_question(
        self, run_id, organisation_id, correlation_id, node, state
    ):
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

    async def _step_approval(
        self, run_id, organisation_id, correlation_id, node, state
    ):
        """Ask for approval and wait for the answer, for up to a day.

        No answer is treated as a rejection.
        """

        self._approval_token += 1
        output = await self._execute(
            run_id, organisation_id, correlation_id, node, state
        )
        if self._honest and not output.get("ok", True):
            return output, "error"

        timed_out = False

        try:
            await workflow.wait_condition(
                self._approval_ready,
                timeout=timedelta(hours=24),
            )
        except TimeoutError:
            timed_out = True

        if self._honest:
            decision = "no_answer" if timed_out else self._decision
            output = {**output, "decision": decision}
            await self._call(
                run_id, organisation_id, correlation_id, node, state, "mirror", output
            )

        if timed_out or self._decision == "rejected":
            return output, "rejected"

        return output, None

    async def _step_agent(self, run_id, organisation_id, correlation_id, node, state):
        """Hand over to an AI agent and wait until it is done, for up to a day.

        Whatever the agent learned is merged into the run's state, for later
        conditions. Its exit reason picks the path. If it never finishes, that is
        ``fallback``.
        """

        self._agent_token += 1
        self._agent_exit = ""
        self._agent_patch = {}
        output = await self._execute(
            run_id, organisation_id, correlation_id, node, state
        )
        if not output.get("ok", True):
            return output, "fallback"

        timed_out = False

        try:
            await workflow.wait_condition(
                self._agent_ready,
                timeout=timedelta(hours=24),
            )
        except TimeoutError:
            timed_out = True

        if timed_out:
            output = {**output, "exit_reason": "fallback", "timed_out": True}

            if self._honest:
                await self._call(
                    run_id,
                    organisation_id,
                    correlation_id,
                    node,
                    state,
                    "mirror",
                    output,
                )

            return output, "fallback"

        patch = dict(self._agent_patch or {})
        if patch:
            state.update(patch)

        exit_reason = str(self._agent_exit or "fallback")
        output = {**output, "exit_reason": exit_reason, "state_patch": patch}
        await self._call(
            run_id, organisation_id, correlation_id, node, state, "mirror", output
        )

        return output, exit_reason

    async def _step_execute(
        self, run_id, organisation_id, correlation_id, node, state, kind
    ):
        """Run a step in the API and choose which labelled path to take next."""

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
        if kind == "human" and self._honest and not output.get("ok", True):
            return output, "error"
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
            retry_policy=_FINALIZE_RETRY if phase == "finalize" else _RETRY,
        )

    async def _stop(
        self,
        run_id,
        organisation_id,
        correlation_id,
        node,
        state,
        status,
        *,
        error="",
    ):
        await self._call(
            run_id,
            organisation_id,
            correlation_id,
            node,
            state,
            "finalize",
            {"status": status, **({"error": error} if error else {})},
        )

        self.stage = {
            "node_id": node.get("id"),
            "phase": status,
            "kind": self._kind(node),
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
        message_id = str((payload or {}).get("message_id") or "")
        if message_id and message_id in self._seen_messages:
            return

        self._seen_messages.add(message_id)
        self.messages.append(payload or {})

    @workflow.signal(name="agent.session.completed")
    async def agent_session_completed(self, payload: dict | None = None) -> None:
        body = payload or {}
        self._agent_exit = str(body.get("exit_reason") or "fallback")
        patch = body.get("state_patch")
        self._agent_patch = patch if isinstance(patch, dict) else {}
        self._agent_seq = self._agent_token

    @workflow.query(name="get_run_status")
    def get_run_status(self) -> dict:
        return self.stage

    def _approval_ready(self) -> bool:
        return self._decision_seq == self._approval_token

    def _agent_ready(self) -> bool:
        return self._agent_seq == self._agent_token

    def _message_ready(self) -> bool:
        return len(self.messages) > self._message_mark

    @staticmethod
    def _kind(node: dict) -> str:
        data_raw = node.get("data")
        data = data_raw if isinstance(data_raw, dict) else {}
        return str(data.get("kind") or "")

    @staticmethod
    def _config(node: dict) -> dict:
        data_raw = node.get("data")
        data = data_raw if isinstance(data_raw, dict) else {}
        config = data.get("config")

        return config if isinstance(config, dict) else {}

    @staticmethod
    def _entry(nodes: list[dict]) -> str | None:
        for node in nodes:
            if VisualDagInterpreterWorkflow._kind(node) == "trigger":
                return str(node.get("id") or "")
        return None

    @staticmethod
    def _problem_label(edges: list[dict], source: str) -> str:
        """The name of the line a failed action should take."""

        labels = {edge.get("label") for edge in edges if edge.get("source") == source}
        return "fallback" if "fallback" in labels and "error" not in labels else "error"

    def _next(
        self, edges: list[dict], source: str, label: str | None, *, exact: bool = False
    ) -> str | None:
        """Where a result leads. ``exact`` refuses to fall back to an unnamed line."""

        outgoing = [edge for edge in edges if edge.get("source") == source]

        if label is None and self._honest:
            outgoing = [
                edge for edge in outgoing if edge.get("label") not in _PROBLEM_LABELS
            ]

        if label is not None:
            matched = [
                edge for edge in outgoing if str(edge.get("label") or "") == label
            ]
            if matched:
                return matched[0].get("target")
            if exact:
                return None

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

    @staticmethod
    def _seconds(raw) -> int:
        try:
            return max(0, int(str(raw or "0")))
        except ValueError:
            return 0

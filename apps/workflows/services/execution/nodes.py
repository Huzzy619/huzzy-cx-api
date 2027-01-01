"""One canvas node. Side effects stay in Django; the worker only waits."""

import logging
from decimal import Decimal

from django.utils import timezone

from apps.actions.services.policy import ensure_refund_definition
from apps.actions.services.submit import submit_action
from apps.common.db import atomic_core
from apps.common.exceptions import KoraError
from apps.common.redaction import redact
from apps.integrations.services.tools.execute import execute_tool
from apps.workflows.models import WorkflowRun, WorkflowRunNode
from apps.workflows.services.execution.runs import load_run
from apps.workflows.services.expressions import ExprError, evaluate
from apps.workflows.services.facts import conversation_facts, with_facts

logger = logging.getLogger(__name__)

# "success" is what a repeated call replays.
_ACTION_WORKED = frozenset({"succeeded", "success", "pending_approval"})
_MISS = frozenset({"disabled", "jev_miss", "jev_low_confidence"})
# Steps that start something and then wait for a person or a conversation.
_WAITING_PHASE = {"agent": "waiting_agent", "approval": "waiting_approval"}


async def apply_node(
    *,
    run_id,
    organisation_id,
    node: dict,
    state: dict | None,
    phase: str,
    output: dict | None = None,
) -> dict:
    """Run one workflow step and record it, on behalf of the Temporal worker.

    ``finalize`` ends the run and ``mirror`` records an output worked out
    elsewhere. Any other phase runs the step. Failures come back in the output so
    the workflow can choose the error path.
    """

    run = await load_run(organisation_id=organisation_id, run_id=run_id)
    raw_data = node.get("data")
    data: dict = raw_data if isinstance(raw_data, dict) else {}
    kind = str(data.get("kind") or "")
    raw_config = data.get("config")
    config: dict = raw_config if isinstance(raw_config, dict) else {}
    node_id = str(node.get("id") or "")
    state = dict(state or {})

    if phase == "finalize":
        status = str((output or {}).get("status") or WorkflowRun.Status.SUCCEEDED)
        await _finish(run.pk, node_id, status, output or {})
        return {"ok": True, "output": output or {}, "status": status}

    if phase == "mirror":
        stored = _as_dict(_public(output or {}))
        await _record(run.pk, node_id, stored, error=_error_of(stored), phase="running")
        return {"ok": True, "output": stored}

    result = await _execute(run, node_id, kind, config, state)
    error = _error_of(result)
    stored = _as_dict(_public(result))
    terminal = kind == "end"
    waiting = "" if error else _WAITING_PHASE.get(kind, "")
    await _record(
        run.pk,
        node_id,
        stored,
        error=error,
        phase="succeeded" if terminal else waiting or "running",
        waiting=bool(waiting),
        run_status=(
            WorkflowRun.Status.SUCCEEDED if terminal else WorkflowRun.Status.RUNNING
        ),
    )

    return {"ok": True, "output": stored}


def _error_of(result: dict) -> str:
    if result.get("ok", True):
        return ""
    return str(
        result.get("error")
        or result.get("error_code")
        or result.get("reason")
        or "failed"
    )


async def _execute(
    run: WorkflowRun,
    node_id: str,
    kind: str,
    config: dict,
    state: dict,
) -> dict:
    """Run a step by its kind.

    Some kinds only return their settings, because the Temporal workflow does the
    waiting. A condition that cannot be read is an error, not ``false``.
    """

    if kind == "trigger":
        return {"ok": True, "event": config.get("event") or ""}
    if kind == "question":
        return {"ok": True, "prompt": config.get("prompt") or ""}

    if kind == "verify":
        return {
            "ok": True,
            "method": config.get("method") or "",
            "note": "prefer_agent_tools",
        }

    if kind == "human":
        return await _human(run, config, state)

    if kind == "agent":
        from apps.workflows.services.execution.agent_session import start_agent_for_node

        return await start_agent_for_node(
            run=run, node_id=node_id, config=config, state=state
        )

    if kind == "timer":
        return {"ok": True, "seconds": config.get("seconds") or "0"}

    if kind == "condition":
        facts = await conversation_facts(
            organisation_id=run.organisation_id,
            interaction_id=state.get("interaction_id"),
        )

        try:
            value = evaluate(
                str(config.get("expression") or ""), with_facts(facts, state)
            )
        except ExprError as exc:
            return {"ok": False, "error": str(exc), "value": False}

        return {"ok": True, "value": value}

    if kind == "end":
        return {"ok": True, "outcome": config.get("outcome") or ""}
    if kind == "subgraph":
        return {"ok": False, "reason": "subgraph_unavailable"}
    if kind == "jev":
        return await _jev(str(config.get("prompt") or ""))
    if kind == "action":
        return await _action(run, node_id, str(config.get("operation") or ""), state)
    if kind == "approval":
        return await _approval(run.pk, node_id, config, state)

    return {"ok": False, "error": "Unknown node."}


async def _human(run: WorkflowRun, config: dict, state: dict) -> dict:
    """Hand the conversation to a person in the step's queue.

    A conversation already offered is left as it is, so a retry does not ring
    someone twice. Ending in an overflow that closes the call counts as nobody
    available.
    """

    from apps.contact_centres.models import Queue
    from apps.interactions.models import Interaction, InteractionAssignment
    from apps.routing.services.escalate import OVERFLOW, escalate_interaction

    interaction_id = state.get("interaction_id")
    queue_raw = str(config.get("queue") or state.get("queue_id") or "").strip()

    if not interaction_id:
        return {"ok": False, "error_code": "interaction_required"}
    if not queue_raw:
        return {"ok": False, "error_code": "queue_required"}

    try:
        from uuid import UUID

        queue_id = UUID(queue_raw)
    except ValueError:
        return {"ok": False, "error_code": "queue_invalid"}

    interaction = await Interaction.objects.filter(
        pk=interaction_id,
        organisation_id=run.organisation_id,
    ).afirst()
    if interaction is None:
        return {"ok": False, "error_code": "interaction_not_found"}

    status = InteractionAssignment.Status
    offer = await interaction.assignments.filter(
        status__in=[status.OFFERED, status.ACCEPTED]
    ).afirst()
    if offer is not None:
        # The AI agent already found someone during the call.
        return {
            "ok": True,
            "queue": str(offer.queue_id or queue_id),
            "status": "already_offered",
            "assignment_id": str(offer.id),
        }

    try:
        outcome = await escalate_interaction(
            interaction=interaction,
            queue_id=queue_id,
            reason="workflow_human_node",
        )
    except KoraError as exc:
        return {"ok": False, "error_code": exc.code, "error": exc.message}

    if getattr(outcome, "status", "") == "rejected":
        return {"ok": False, "error_code": "handover_rejected"}

    # A queue that is gone or switched off falls back to the centre's first queue.
    used = str(getattr(outcome, "queue_id", None) or queue_id)

    if (
        outcome.status == OVERFLOW
        and outcome.overflow_action == Queue.OverflowAction.TERMINATE
    ):
        return {"ok": False, "error_code": "nobody_available", "queue": used}

    return {
        "ok": True,
        "queue": used,
        "status": getattr(outcome, "status", "escalated"),
        "assignment_id": str(getattr(outcome, "assignment_id", "") or ""),
    }


async def _jev(prompt: str) -> dict:
    from apps.ai_core.decisions import decide_choice

    decision = await decide_choice(transcript=prompt)
    source = decision.source

    return {
        "ok": True,
        "route": decision.route if source not in _MISS else "fallback",
        "source": source,
        "confidence": decision.confidence,
        "trace": decision.trace,
    }


async def _action(run: WorkflowRun, node_id: str, operation: str, state: dict) -> dict:
    interaction_id = state.get("interaction_id")
    if not operation or not interaction_id:
        return {"ok": False, "error_code": "interaction_required"}

    try:
        result = await execute_tool(
            organisation_id=run.organisation_id,
            interaction_id=interaction_id,
            tool_name=operation,
            parameters={},
            idempotency_key=f"{run.id}:{node_id}",
        )
    except KoraError as exc:
        code = exc.context.get("error_code") or exc.code
        return {"ok": False, "error_code": code, "error": exc.message}

    if result.status not in _ACTION_WORKED:
        return {
            "ok": False,
            "error_code": f"action_{result.status}",
            "status": result.status,
        }

    return {
        "ok": True,
        "status": result.status,
        "result": _public(result.structured_result),
    }


@atomic_core
def _approval(run_id, node_id: str, config: dict, state: dict) -> dict:
    """Ask for approval for this step, once per run and step.

    Temporal may run the step again, so an existing request is returned instead of
    a second one.
    """

    from apps.actions.models import ActionRequest

    run = WorkflowRun.objects.select_for_update().get(pk=run_id)
    existing = ActionRequest.objects.filter(
        workflow_run_id=run.id,
        payload__node_id=node_id,
    ).first()
    if existing is not None:
        return {"ok": True, "request_id": str(existing.id), "replayed": True}

    interaction_id = state.get("interaction_id")
    if not interaction_id:
        return {"ok": False, "error_code": "interaction_required"}

    code = str(config.get("action") or "").strip()

    try:
        amount = Decimal(str(config.get("amount") or "0"))
    except Exception:
        return {"ok": False, "error": "Amount is not a decimal."}

    if code == "refund":
        ensure_refund_definition(run.organisation)

    try:
        request = submit_action.sync(
            organisation_id=run.organisation_id,
            interaction_id=interaction_id,
            code=code,
            amount=amount,
            payload={"node_id": node_id, "workflow_run_id": str(run.id)},
            user_id=None,
            initiated_by="ai_agent",
            is_service=True,
            workflow_run_id=run.id,
        )
    except KoraError as exc:
        return {"ok": False, "error_code": exc.code, "error": exc.message}

    return {"ok": True, "request_id": str(request.id)}


@atomic_core
def _finish(run_id, node_id: str, status: str, output: dict) -> None:
    """Close the run and whichever steps are still open.

    A run that reached an end step records it. One that stopped early marks the
    step it stopped at, with the error.
    """

    if status not in WorkflowRun.Status.values:
        status = WorkflowRun.Status.FAILED

    run = WorkflowRun.objects.select_for_update().get(pk=run_id)
    run.status = status
    run.snapshot = {"node_id": node_id, "phase": status}
    run.state_json = {**(run.state_json or {}), "outcome": output.get("outcome") or ""}
    run.save(update_fields=["status", "snapshot", "state_json", "updated_at"])
    reached_end = status == WorkflowRun.Status.SUCCEEDED or output.get("outcome")
    if reached_end:
        _write_node(run, node_id, _as_dict(_public(output)), error="")
    elif node_id:
        _stop_at(run, node_id, str(output.get("error") or ""))

    # Nothing is still going once the run is over.
    run.nodes.filter(status=WorkflowRunNode.Status.RUNNING).update(
        status=WorkflowRunNode.Status.SUCCEEDED, finished_at=timezone.now()
    )


def _stop_at(run, node_id: str, error: str) -> None:
    """The run ended early here: keep what the step said, or add why."""

    row = run.nodes.filter(node_id=node_id).first()
    if row is not None and (row.error or not error):
        return

    _write_node(run, node_id, row.output_summary if row else {}, error=error)


@atomic_core
def _record(
    run_id,
    node_id: str,
    output: dict,
    *,
    error: str,
    phase: str,
    waiting: bool = False,
    run_status: str | None = None,
) -> None:
    run = WorkflowRun.objects.select_for_update().get(pk=run_id)
    _write_node(run, node_id, output, error=error, waiting=waiting)
    _merge(run, node_id, output, phase=phase, run_status=run_status)


def _merge(
    run,
    node_id: str,
    output: dict,
    *,
    phase: str,
    run_status: str | None = None,
) -> None:
    state = dict(run.state_json or {})
    node_state = dict(state.get("node") or {})
    node_state[node_id] = output
    state["node"] = node_state
    run.state_json = state
    run.snapshot = {"node_id": node_id, "phase": phase}
    fields = ["state_json", "snapshot", "updated_at"]

    if run_status:
        run.status = run_status
        fields.append("status")

    run.save(update_fields=fields)


def _write_node(
    run, node_id: str, output: dict, *, error: str, waiting: bool = False
) -> None:
    now = timezone.now()
    status = WorkflowRunNode.Status.SUCCEEDED

    if error:
        status = WorkflowRunNode.Status.FAILED
    elif waiting:
        status = WorkflowRunNode.Status.RUNNING

    values = {
        "status": status,
        "output_summary": output,
        "error": error[:2000],
        "finished_at": None if waiting and not error else now,
    }

    WorkflowRunNode.objects.update_or_create(
        run=run,
        node_id=node_id,
        defaults=values,
        create_defaults={**values, "input_summary": {}, "started_at": now},
    )


def _public(value):
    return redact(value, max_items=20, max_chars=500)


def _as_dict(value) -> dict:
    return value if isinstance(value, dict) else {"value": value}

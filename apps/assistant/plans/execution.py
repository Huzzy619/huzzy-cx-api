"""Run an approved plan's steps (ASK-PLAN-20 to 22, 30).

The plan workflow calls these, one step at a time, through internal routes;
tests call ``execute_plan_inline``. Each step runs as the plan's creator with
their role as it is *now*: a permission lost since approval fails the step
with ``permission_revoked``.

A high-risk step first waits for someone else's approval (``approvals.py``):
``run_step`` then returns ``awaiting_approval`` and the workflow asks again
later. Steps that need a waiting step wait too; the others go ahead.

A step runs at most once per idempotency key. A step found ``running`` (the
worker died mid-step) or ``unknown`` (the outcome is unclear) is checked with
the tool's ``observe`` before anything runs again.
"""

import logging
from typing import Any

from django.utils import timezone

from apps.assistant.models import AssistantPlan, PlanStep
from apps.assistant.plans import approvals, events, references, state
from apps.assistant.services.changes.writes import writes_allowed
from apps.assistant.tools import registry
from apps.assistant.tools.spec import StepBlocked, ToolContext
from apps.audit.models import AuditEvent, arecord_audit_event
from apps.common.permissions import permissions_for_role
from apps.common.security import SecurityContext
from apps.organisations.models import Organisation

logger = logging.getLogger(__name__)

Plan = AssistantPlan.Status
Step = PlanStep.Status

PERMISSION_REVOKED = "permission_revoked"
PRECONDITION_FAILED = "precondition_failed"
EXECUTE_ERROR = "execute_error"
DEPENDENCY_FAILED = "dependency_failed"


async def creator_principal(plan: AssistantPlan) -> SecurityContext | None:
    """The plan's creator as they are now, or None if no longer a member."""

    from apps.identity.models import OrganisationMembership

    membership = await OrganisationMembership.objects.filter(
        organisation_id=plan.organisation_id,
        user_id=plan.created_by_id,
        status=OrganisationMembership.Status.ACTIVE,
    ).afirst()
    if membership is None:
        return None

    return SecurityContext(
        user_id=str(plan.created_by_id),
        organisation_id=str(plan.organisation_id),
        membership_id=str(membership.id),
        role=membership.role,
        scopes=list(permissions_for_role(membership.role)),
    )


async def outline(plan_id) -> dict[str, Any]:
    """The steps the workflow should run, in order, with the steps each needs."""

    plan = await AssistantPlan.objects.aget(pk=plan_id)
    steps = [
        {"index": index, "depends_on": list(depends_on or [])}
        async for index, depends_on in PlanStep.objects.filter(plan=plan, included=True)
        .order_by("index")
        .values_list("index", "depends_on")
    ]
    return {"status": plan.status, "steps": steps}


async def _settle_step(step: PlanStep, to: str, **fields: Any) -> None:
    state.move(step, to)

    for name, value in fields.items():
        setattr(step, name, value)

    if to in state.STEP_SETTLED:
        step.finished_at = timezone.now()

    await step.asave()
    await events.publish_plan(step.plan_id)


async def _audit_step(plan: AssistantPlan, step: PlanStep, ok: bool) -> None:
    await arecord_audit_event(
        organisation=Organisation(pk=plan.organisation_id),
        actor_type=AuditEvent.ActorType.USER,
        actor_id=str(plan.created_by_id),
        action=f"assistant.step.{'succeeded' if ok else 'failed'}",
        resource_type="assistant_plan",
        resource_id=str(plan.id),
        metadata={
            "via": "ask_kora",
            "plan_id": str(plan.id),
            "step_index": step.index,
            "tool": step.tool_name,
            "description": step.description,
            "before": step.preview.get("before", ""),
            "after": step.preview.get("after", ""),
            "result": step.result,
            "error_code": step.error_code,
        },
    )


def _undo_fields(spec, args, result: dict[str, Any]) -> dict[str, Any]:
    """What Undo and "until" need, from a done step (ASK-PLAN-40, 42)."""

    contract = spec.write
    inverse = contract.inverse(args, result) if contract.inverse else None
    if inverse is None:
        return {}

    now = timezone.now()
    until = getattr(args, "until", None)

    return {
        "inverse": inverse,
        "undo_until": max(now + contract.undo_window, until or now),
        "revert_at": until,
    }


async def _finish_step(
    plan: AssistantPlan,
    step: PlanStep,
    result: dict[str, Any] | None,
    error=None,
    *,
    undo: dict[str, Any] | None = None,
) -> None:
    if error is None:
        await _settle_step(step, Step.SUCCEEDED, result=result, **(undo or {}))
    else:
        code, text = error
        await _settle_step(step, Step.FAILED, error_code=code, error_text=text)

    request = await approvals.approval_for(step)
    if request is not None:
        await approvals.mark_done(request, error is None)

    await _audit_step(plan, step, error is None)


async def _needs_waiting(plan: AssistantPlan, step: PlanStep) -> bool:
    """Ask for approval when the step needs it. True while it waits."""

    if step.status == Step.PENDING and step.risk == PlanStep.Risk.HIGH:
        request = await approvals.request_approval(plan, step)
        if request is None:
            return False  # the organisation no longer sends this for approval

        await _settle_step(step, Step.AWAITING_APPROVAL)
        return True

    if step.status != Step.AWAITING_APPROVAL:
        return False

    request = await approvals.approval_for(step)
    verdict = await approvals.verdict(request) if request else "approved"
    if verdict == "waiting":
        return True

    if verdict == "approved":
        state.move(step, Step.RUNNING)
        await step.asave(update_fields=["status", "updated_at"])
        return False

    rejected = verdict == "rejected"
    await _settle_step(
        step,
        Step.FAILED,
        error_code=approvals.APPROVAL_REJECTED
        if rejected
        else approvals.APPROVAL_EXPIRED,
        error_text=(
            "An approver turned this change down."
            if rejected
            else "Nobody approved this change in time."
        ),
    )

    await _audit_step(plan, step, False)

    return False


async def _resolved_args(plan: AssistantPlan, step: PlanStep) -> dict[str, Any]:
    """The step's arguments with what earlier steps made filled in (AK13)."""

    if not step.depends_on:
        return step.args

    results = {
        index + 1: result or {}
        async for index, result in PlanStep.objects.filter(
            plan=plan, index__in=step.depends_on
        ).values_list("index", "result")
    }
    return references.resolve(step.args, results)


async def run_step(plan_id, index: int) -> dict[str, Any]:
    """Run one step if it should run. Returns its status."""

    plan = await AssistantPlan.objects.aget(pk=plan_id)
    step = await PlanStep.objects.aget(plan=plan, index=index)
    if step.status in state.STEP_SETTLED:
        return {"status": step.status}
    if plan.status != Plan.RUNNING:
        return {"status": step.status}

    earlier = {
        other.index: other.status
        async for other in PlanStep.objects.filter(
            plan=plan, index__in=step.depends_on or []
        )
    }
    if any(status in state.STEP_OPEN for status in earlier.values()):
        return {"status": step.status}  # a step it needs hasn't finished

    if any(status != Step.SUCCEEDED for status in earlier.values()):
        await _settle_step(
            step,
            Step.SKIPPED,
            error_code=DEPENDENCY_FAILED,
            error_text="Skipped: a step it needs didn't run.",
        )
        return {"status": step.status}

    spec = registry.get(step.tool_name)
    principal = await creator_principal(plan)
    scope = spec.scope_for(principal) if spec and principal else None
    if (
        spec is None
        or spec.write is None
        or principal is None
        or scope is None
        or not await writes_allowed(principal)
    ):
        if step.status in {Step.PENDING, Step.AWAITING_APPROVAL}:
            state.move(step, Step.RUNNING)

        await _finish_step(
            plan,
            step,
            None,
            (PERMISSION_REVOKED, "You no longer have access to make this change."),
        )
        return {"status": step.status}

    if await _needs_waiting(plan, step):
        return {"status": step.status}
    if step.status in state.STEP_SETTLED:
        return {"status": step.status}

    ctx = ToolContext(principal=principal, scope=scope)

    try:
        args = spec.args_model.model_validate(await _resolved_args(plan, step))
    except references.UnknownReference as missing:
        if step.status == Step.PENDING:
            state.move(step, Step.RUNNING)

        await _finish_step(plan, step, None, (PRECONDITION_FAILED, str(missing)))
        return {"status": step.status}

    key = step.idempotency_key

    if step.status in {Step.RUNNING, Step.UNKNOWN} and step.attempts:
        # A run before this one stopped without saying what happened.
        observed = await spec.write.observe(ctx, args, key)
        if observed is not None:
            await _finish_step(
                plan, step, observed, undo=_undo_fields(spec, args, observed)
            )
            return {"status": step.status}

        if step.status == Step.UNKNOWN:
            await _finish_step(
                plan, step, None, (EXECUTE_ERROR, "This change didn't go through.")
            )
            return {"status": step.status}

    if step.status == Step.PENDING:
        state.move(step, Step.RUNNING)

    step.attempts += 1
    step.started_at = step.started_at or timezone.now()
    await step.asave(update_fields=["status", "attempts", "started_at", "updated_at"])
    await events.publish_plan(plan.id)

    try:
        result = await spec.write.execute(ctx, args, key)
    except StepBlocked as blocked:
        await _finish_step(plan, step, None, (PRECONDITION_FAILED, str(blocked)))
        return {"status": step.status}
    except Exception:  # noqa: BLE001 - the outcome is unknown, not failed
        logger.warning(
            "plan step raised plan=%s step=%s", plan.id, index, exc_info=True
        )
        # Reconcile: ask the system what happened; never run it blindly again.
        await _settle_step(step, Step.UNKNOWN)
        observed = await spec.write.observe(ctx, args, key)
        if observed is not None:
            await _finish_step(
                plan, step, observed, undo=_undo_fields(spec, args, observed)
            )
        else:
            await _finish_step(
                plan, step, None, (EXECUTE_ERROR, "This change didn't go through.")
            )

        return {"status": step.status}

    await _finish_step(plan, step, result, undo=_undo_fields(spec, args, result))
    return {"status": step.status}


async def finish(plan_id) -> dict[str, Any]:
    """Settle the plan from its steps, then tell the user."""

    plan = await AssistantPlan.objects.aget(pk=plan_id)
    steps = [step async for step in PlanStep.objects.filter(plan=plan)]

    if plan.status == Plan.RUNNING:
        # Anything still pending was left by a stop that raced the workflow.
        for step in steps:
            if step.status in {Step.PENDING, Step.AWAITING_APPROVAL}:
                step.status = Step.CANCELLED
                await step.asave(update_fields=["status", "updated_at"])

        state.move(plan, state.settled_status(steps))
        plan.finished_at = timezone.now()
        await plan.asave(update_fields=["status", "finished_at", "updated_at"])

        await arecord_audit_event(
            organisation=Organisation(pk=plan.organisation_id),
            actor_type=AuditEvent.ActorType.USER,
            actor_id=str(plan.created_by_id),
            action="assistant.plan.settled",
            resource_type="assistant_plan",
            resource_id=str(plan.id),
            metadata={"via": "ask_kora", "status": plan.status, "title": plan.title},
        )

        if plan.origin == AssistantPlan.Origin.UNDO:
            from apps.assistant.plans.followups import mark_undone

            await mark_undone(plan)

    view = await events.publish_plan(plan.id)
    await events.push_plan(
        view, organisation_id=plan.organisation_id, user_id=plan.created_by_id
    )

    return {"status": plan.status}


async def run_ready_steps(plan_id) -> list[int]:
    """One pass over the plan: run each step that can run now. Returns the
    steps still open (waiting for approval, or for a step that waits)."""

    open_steps = []
    for item in (await outline(plan_id))["steps"]:
        result = await run_step(plan_id, item["index"])
        if result["status"] not in state.STEP_SETTLED:
            open_steps.append(item["index"])

    return open_steps


async def execute_plan_inline(plan_id) -> dict[str, Any]:
    """The workflow's work, in this process (tests, ``ASSISTANT_PLAN_EXECUTOR``
    = inline). With steps waiting for approval it stops; the approver's
    decision runs it again (``starter.nudge_plan``)."""

    if await run_ready_steps(plan_id):
        plan = await AssistantPlan.objects.aget(pk=plan_id)
        return {"status": plan.status}
    return await finish(plan_id)

"""Undo and retry: new plans drafted from a settled one (ASK-PLAN-40, 41).

Undo reverses the done steps that can still be undone, last first. Steps that
can't be undone are listed, left out, so the user sees what stays as it is.
Retry runs the failed and skipped steps again, previewed afresh.

Both are ordinary plans: the user reviews and approves them on their card,
and they run like any other plan. Neither is ever run without approval.
"""

from typing import Any

from django.utils import timezone

from apps.assistant.models import AssistantPlan, PlanStep
from apps.assistant.plans import events, state
from apps.assistant.plans.decisions import PlanConflict
from apps.assistant.plans.drafting import _save_plan, draft_steps
from apps.audit.models import AuditEvent, arecord_audit_event
from apps.common.exceptions import NotFoundError
from apps.common.security import SecurityContext
from apps.organisations.models import Organisation

Origin = AssistantPlan.Origin
Step = PlanStep.Status


async def _settled_plan(plan_id, principal: SecurityContext) -> AssistantPlan:
    plan = await AssistantPlan.objects.filter(
        pk=plan_id,
        organisation_id=principal.organisation_id,
        created_by_id=principal.user_id,
    ).afirst()
    if plan is None:
        raise NotFoundError("Plan not found.")
    if plan.status not in state.PLAN_SETTLED:
        raise PlanConflict("Wait for this plan to finish first.")

    return plan


async def _open_follow_up(plan: AssistantPlan, origin: str) -> AssistantPlan | None:
    """An undo or retry of this plan the user hasn't decided yet."""

    return await AssistantPlan.objects.filter(
        source_plan=plan,
        origin=origin,
        status=AssistantPlan.Status.AWAITING_USER,
        expires_at__gt=timezone.now(),
    ).afirst()


async def _save_follow_up(
    plan: AssistantPlan, principal: SecurityContext, origin: str, steps: list[dict]
) -> AssistantPlan:
    count = await AssistantPlan.objects.filter(source_plan=plan, origin=origin).acount()
    follow_up = await _save_plan(
        organisation_id=principal.organisation_id,
        thread_id=plan.thread_id,
        user_id=principal.user_id,
        source_call_id=f"{origin}:{plan.id}:{count}",
        rationale=plan.rationale,
        steps=steps,
        origin=origin,
        source_plan_id=plan.id,
    )

    await arecord_audit_event(
        organisation=Organisation(pk=plan.organisation_id),
        actor_type=AuditEvent.ActorType.USER,
        actor_id=str(principal.user_id),
        action=f"assistant.plan.{origin}_drafted",
        resource_type="assistant_plan",
        resource_id=str(follow_up.id),
        metadata={"via": "ask_kora", "source_plan_id": str(plan.id)},
    )

    return follow_up


async def undo_plan(
    plan_id, principal: SecurityContext, *, timezone_name: str = "UTC"
) -> dict[str, Any]:
    """Draft the plan that reverses this one's done changes."""

    plan = await _settled_plan(plan_id, principal)
    existing = await _open_follow_up(plan, Origin.UNDO)
    if existing is not None:
        return await events.load_view(existing.id)

    done = [
        step
        async for step in PlanStep.objects.filter(
            plan=plan, status=Step.SUCCEEDED
        ).order_by("-index")
    ]

    undoable = [step for step in done if events.can_undo(step)]
    if not undoable:
        raise PlanConflict("Nothing in this plan can be undone now.")

    calls = [
        {
            "id": f"undo:{plan.id}:{step.index}",
            "name": (step.inverse or {})["tool"],
            "args": (step.inverse or {})["args"],
        }
        for step in undoable
    ]

    steps = await draft_steps(principal, timezone_name, calls)
    for step, source in zip(steps, undoable, strict=True):
        step["preview"] = {**step["preview"], "undoes": source.index}

    for source in done:
        if source.inverse:
            continue
        steps.append(
            {
                "args": {},
                "description": f"Stays as it is: {source.description}",
                "preview": {},
                "status": Step.BLOCKED,
                "blocked_reason": "This change can't be undone.",
                "tool_name": source.tool_name,
                "tool_call_id": f"undo:{plan.id}:{source.index}",
                "risk": PlanStep.Risk.LOW,
                "included": False,
            }
        )

    follow_up = await _save_follow_up(plan, principal, Origin.UNDO, steps)
    return await events.publish_plan(follow_up.id)


async def retry_plan(
    plan_id, principal: SecurityContext, *, timezone_name: str = "UTC"
) -> dict[str, Any]:
    """Draft the plan that runs this one's failed and skipped steps again."""

    plan = await _settled_plan(plan_id, principal)
    existing = await _open_follow_up(plan, Origin.RETRY)
    if existing is not None:
        return await events.load_view(existing.id)

    failed = [
        step
        async for step in PlanStep.objects.filter(
            plan=plan, included=True, status__in=events.RETRYABLE
        ).order_by("index")
    ]
    if not failed:
        raise PlanConflict("Nothing in this plan needs running again.")

    calls = [
        {
            "id": f"retry:{plan.id}:{step.index}",
            "name": step.tool_name,
            "args": step.args,
        }
        for step in failed
    ]

    steps = await draft_steps(principal, timezone_name, calls)
    follow_up = await _save_follow_up(plan, principal, Origin.RETRY, steps)

    return await events.publish_plan(follow_up.id)


async def mark_undone(undo: AssistantPlan) -> None:
    """An undo plan finished: mark the changes it reversed, and the plan they
    came from once every change it made is reversed."""

    if undo.source_plan_id is None:
        return

    reversed_indexes = [
        step.preview.get("undoes")
        async for step in PlanStep.objects.filter(plan=undo, status=Step.SUCCEEDED)
    ]
    await PlanStep.objects.filter(
        plan_id=undo.source_plan_id,
        index__in=[index for index in reversed_indexes if index is not None],
        reverted_at__isnull=True,
    ).aupdate(reverted_at=timezone.now())

    source = await AssistantPlan.objects.aget(pk=undo.source_plan_id)
    left = await PlanStep.objects.filter(
        plan=source, status=Step.SUCCEEDED, reverted_at__isnull=True
    ).aexists()
    if not left and AssistantPlan.Status.UNDONE in state.PLAN_MOVES.get(
        source.status, set()
    ):
        state.move(source, AssistantPlan.Status.UNDONE)
        await source.asave(update_fields=["status", "updated_at"])

    await events.publish_plan(source.id)

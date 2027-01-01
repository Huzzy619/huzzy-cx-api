""" "Until 15:00": a done step whose change was for a while reverts by itself
(ASK-PLAN-42).

A step whose arguments carry ``until`` records ``revert_at`` when it
succeeds. A beat task runs the step's inverse at that time, as the plan's
creator, once (its key is the step's key plus ``:revert``). The user was
shown the end time on the plan card when they approved it, so this needs no
second approval.
"""

import logging

from django.utils import timezone

from apps.assistant.models import AssistantPlan, PlanStep
from apps.assistant.plans import events
from apps.assistant.plans.execution import creator_principal
from apps.assistant.tools import registry
from apps.assistant.tools.spec import ToolContext
from apps.audit.models import AuditEvent, arecord_audit_event
from apps.organisations.models import Organisation

logger = logging.getLogger(__name__)

BATCH = 50


async def revert_step(step: PlanStep) -> bool:
    """Run the step's inverse. True when the change was reverted."""

    plan = await AssistantPlan.objects.aget(pk=step.plan_id)
    inverse = step.inverse or {}
    spec = registry.get(inverse.get("tool", ""))
    principal = await creator_principal(plan)
    scope = spec.scope_for(principal) if spec and principal else None
    if spec is None or spec.write is None or principal is None or scope is None:
        logger.warning("revert skipped: no access plan=%s step=%s", plan.id, step.index)
        await PlanStep.objects.filter(pk=step.pk).aupdate(revert_at=None)
        return False

    ctx = ToolContext(principal=principal, scope=scope)
    args = spec.args_model.model_validate(inverse.get("args") or {})
    key = f"{step.idempotency_key}:revert"
    result = await spec.write.observe(ctx, args, key)
    if result is None:
        result = await spec.write.execute(ctx, args, key)

    await PlanStep.objects.filter(pk=step.pk).aupdate(reverted_at=timezone.now())

    await arecord_audit_event(
        organisation=Organisation(pk=plan.organisation_id),
        actor_type=AuditEvent.ActorType.USER,
        actor_id=str(plan.created_by_id),
        action="assistant.step.reverted",
        resource_type="assistant_plan",
        resource_id=str(plan.id),
        metadata={
            "via": "ask_kora",
            "step_index": step.index,
            "tool": inverse.get("tool"),
            "description": step.description,
            "result": result,
            "reason": "until",
        },
    )

    await events.publish_plan(plan.id)

    return True


async def revert_due_steps() -> int:
    """Revert every change whose time is up. Returns how many."""

    due = [
        step
        async for step in PlanStep.objects.filter(
            status=PlanStep.Status.SUCCEEDED,
            revert_at__lte=timezone.now(),
            reverted_at__isnull=True,
            inverse__isnull=False,
        ).order_by("revert_at")[:BATCH]
    ]

    reverted = 0
    for step in due:
        try:
            reverted += await revert_step(step)
        except Exception:  # noqa: BLE001 - one bad step never blocks the rest
            logger.warning("revert failed step=%s", step.pk, exc_info=True)

    return reverted

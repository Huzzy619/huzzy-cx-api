"""What the user decides about a plan: approve, reject, edit, refresh, stop.

Approval names the revision the user saw; anything else is refused
(ASK-PLAN-12). Approving moves the plan to ``running`` and writes the
``assistant_plan.approved`` outbox event in the same transaction: the outbox
consumer starts the plan's workflow (``starter.py``).
"""

from typing import Any
from uuid import UUID

from django.db.models import F
from django.utils import timezone

from apps.actions.models import ActionRequest
from apps.assistant.models import AssistantPlan, PlanStep
from apps.assistant.plans import events, state
from apps.assistant.plans.drafting import (
    PLAN_TTL,
    args_hash,
    plan_title,
    preview_step,
)
from apps.assistant.services.changes.writes import writes_allowed
from apps.assistant.tools import registry
from apps.audit.models import AuditEvent, record_audit_event
from apps.common.db import atomic_core
from apps.common.exceptions import (
    KoraError,
    NotFoundError,
    PermissionDeniedError,
    RateLimitedError,
)
from apps.common.outbox import write_outbox_event
from apps.common.security import SecurityContext
from apps.organisations.models import Organisation

APPROVED_EVENT = "assistant_plan.approved"
# Running plans at once (ASK-PLAN-51).
MAX_RUNNING_PER_USER = 3
MAX_RUNNING_PER_ORGANISATION = 20

Plan = AssistantPlan.Status
Step = PlanStep.Status


class PlanConflict(KoraError):
    """The plan isn't in a state where this decision applies."""

    code = "plan_conflict"
    http_status = 409


class StaleRevision(PlanConflict):
    code = "plan_stale_revision"


class PlanExpired(PlanConflict):
    code = "plan_expired"


def _mine(plan_id, principal: SecurityContext) -> AssistantPlan:
    plan = (
        AssistantPlan.objects.select_for_update()
        .filter(
            pk=plan_id,
            organisation_id=principal.organisation_id,
            created_by_id=principal.user_id,
        )
        .first()
    )
    if plan is None:
        raise NotFoundError("Plan not found.")

    return plan


def _waiting(plan: AssistantPlan, revision: int | None) -> None:
    if plan.status != Plan.AWAITING_USER:
        raise PlanConflict("This plan has already been decided.")
    if events.is_expired(plan):
        raise PlanExpired("This plan expired. Refresh it to check it again.")
    if revision is not None and revision != plan.revision:
        raise StaleRevision("This plan changed since you saw it. Review it again.")


def _audit(plan: AssistantPlan, principal: SecurityContext, action: str, **extra):
    record_audit_event(
        organisation=Organisation(pk=plan.organisation_id),
        actor_type=AuditEvent.ActorType.USER,
        actor_id=str(principal.user_id),
        action=action,
        resource_type="assistant_plan",
        resource_id=str(plan.id),
        metadata={"via": "ask_kora", "title": plan.title, **extra},
    )


# Approve ------------------------------------------------------------------------


@atomic_core
def _approve(
    plan_id, principal: SecurityContext, revision: int, step_up_method: str = ""
) -> bool:
    """True when this call approved it; False when it already was (a graph
    node that resumes approves again)."""

    plan = _mine(plan_id, principal)
    if plan.status == Plan.RUNNING and plan.revision == revision:
        return False

    _waiting(plan, revision)
    steps = list(PlanStep.objects.select_for_update().filter(plan=plan))
    included = [step for step in steps if step.included]
    if not included:
        raise PlanConflict("Pick at least one step to run.")
    if any(step.status == Step.BLOCKED for step in included):
        raise PlanConflict("Fix or leave out the blocked steps first.")

    left_out = {step.index for step in steps if not step.included}
    for step in included:
        needed = left_out.intersection(step.depends_on or [])
        if needed:
            raise PlanConflict(
                f"Step {step.index + 1} uses what step {min(needed) + 1} makes. "
                f"Include step {min(needed) + 1}, or leave step {step.index + 1} out."
            )

    running = AssistantPlan.objects.filter(status=Plan.RUNNING)
    if running.filter(created_by_id=principal.user_id).count() >= MAX_RUNNING_PER_USER:
        raise RateLimitedError("You have 3 plans running. Wait for one to finish.")

    organisation_running = running.filter(organisation_id=plan.organisation_id)
    if organisation_running.count() >= MAX_RUNNING_PER_ORGANISATION:
        raise RateLimitedError("Too many plans are running. Try again shortly.")

    for step in steps:
        if step.included:
            state.move(step, Step.PENDING)
            step.idempotency_key = f"{plan.id}:{step.index}"
        else:
            state.move(step, Step.SKIPPED)

        step.save(update_fields=["status", "idempotency_key", "updated_at"])

    state.move(plan, Plan.RUNNING)
    plan.approved_at = timezone.now()
    plan.approved_by_id = UUID(str(principal.user_id))
    plan.approved_via = (
        AssistantPlan.ApprovedVia.VOICE
        if plan.spoken_ok_revision == revision
        else AssistantPlan.ApprovedVia.TAP
    )

    plan.workflow_id = f"assistant-plan:{plan.id}"
    plan.save(
        update_fields=[
            "status",
            "approved_at",
            "approved_by",
            "approved_via",
            "workflow_id",
            "updated_at",
        ]
    )

    write_outbox_event(
        organisation=Organisation(pk=plan.organisation_id),
        aggregate_type="assistant_plan",
        aggregate_id=plan.id,
        event_type=APPROVED_EVENT,
        payload={
            "plan_id": str(plan.id),
            "steps": len(included),
            "approved_via": plan.approved_via,
        },
    )

    _audit(
        plan,
        principal,
        "assistant.plan.approved",
        steps=len(included),
        step_up=step_up_method,
        approved_via=plan.approved_via,
    )

    return True


async def approve(plan_id, principal: SecurityContext, revision: int) -> dict[str, Any]:
    from apps.assistant.plans import step_up

    if not await writes_allowed(principal):
        raise PermissionDeniedError("Ask Kora can't make changes for you here.")

    plan = await AssistantPlan.objects.filter(
        pk=plan_id, created_by_id=principal.user_id
    ).afirst()
    method = ""

    if plan is not None and plan.needs_step_up and plan.status == Plan.AWAITING_USER:
        method = await step_up.require(plan_id, principal.user_id)
    if await _approve(plan_id, principal, revision, method):
        await step_up.spend(plan_id, principal.user_id)

    return await events.publish_plan(plan_id)


async def approve_follow_up(
    plan_id, principal: SecurityContext, revision: int
) -> dict[str, Any]:
    """Approve an undo or retry plan from its card. A plan proposed in a
    conversation is approved there, where the conversation waits for it."""

    plan = await AssistantPlan.objects.filter(
        pk=plan_id,
        organisation_id=principal.organisation_id,
        created_by_id=principal.user_id,
    ).afirst()
    if plan is None:
        raise NotFoundError("Plan not found.")
    if plan.origin == AssistantPlan.Origin.CHAT:
        raise PlanConflict("Approve this plan in its conversation.")

    return await approve(plan_id, principal, revision)


# Reject -------------------------------------------------------------------------


@atomic_core
def _reject(plan_id, principal: SecurityContext) -> None:
    plan = _mine(plan_id, principal)
    if plan.status == Plan.REJECTED:
        return
    if plan.status != Plan.AWAITING_USER:
        raise PlanConflict("This plan has already been decided.")

    PlanStep.objects.filter(plan=plan).update(status=Step.CANCELLED)
    state.move(plan, Plan.REJECTED)
    plan.finished_at = timezone.now()
    plan.save(update_fields=["status", "finished_at", "updated_at"])
    _audit(plan, principal, "assistant.plan.rejected")


async def reject(plan_id, principal: SecurityContext) -> dict[str, Any]:
    await _reject(plan_id, principal)
    return await events.publish_plan(plan_id)


# Edit and refresh ------------------------------------------------------------------


@atomic_core
def _save_step(
    plan_id,
    principal: SecurityContext,
    revision: int,
    index: int,
    fields: dict[str, Any] | None,
    included: bool | None,
) -> None:
    plan = _mine(plan_id, principal)
    _waiting(plan, revision)
    step = PlanStep.objects.select_for_update().get(plan=plan, index=index)

    if fields is not None:
        step.args = fields["args"]
        step.args_hash = args_hash(fields["args"])
        step.description = fields["description"]
        step.preview = fields["preview"]
        step.status = fields["status"]
        step.blocked_reason = fields["blocked_reason"]

    if included is not None:
        step.included = included

    step.save()
    plan.title = current_title(plan)
    plan.revision = F("revision") + 1
    plan.save(update_fields=["title", "revision", "updated_at"])


def current_title(plan: AssistantPlan) -> str:
    """The title of what will run now, so an edit or a step left out shows
    in the title, the toast and "My plans" too."""

    steps = PlanStep.objects.filter(plan=plan).order_by("index")
    included = [step.description for step in steps if step.included]
    return plan_title(included or [step.description for step in steps])


async def edit_step(
    plan_id,
    principal: SecurityContext,
    *,
    index: int,
    revision: int,
    changes: dict[str, Any] | None = None,
    included: bool | None = None,
    timezone_name: str = "UTC",
) -> dict[str, Any]:
    """Change a step's editable fields or whether it runs. The dry run runs
    again on the new arguments, and the revision goes up."""

    step = await PlanStep.objects.filter(
        plan_id=plan_id,
        plan__created_by_id=principal.user_id,
        plan__organisation_id=principal.organisation_id,
        index=index,
    ).afirst()
    if step is None:
        raise NotFoundError("Step not found.")

    fields = None

    if changes:
        spec = registry.get(step.tool_name)
        allowed = set(spec.write.editable_fields) if spec and spec.write else set()
        locked = set(changes) - allowed
        if locked or spec is None:
            raise PlanConflict(f"These can't be changed: {', '.join(sorted(locked))}.")

        fields = await preview_step(
            spec, principal, timezone_name, {**step.args, **changes}
        )

    await _save_step(plan_id, principal, revision, index, fields, included)
    return await events.publish_plan(plan_id)


@atomic_core
def _save_refresh(
    plan_id, principal: SecurityContext, revision: int, steps: dict[int, dict]
) -> None:
    plan = _mine(plan_id, principal)
    if plan.status != Plan.AWAITING_USER:
        raise PlanConflict("This plan has already been decided.")
    if revision != plan.revision:
        raise StaleRevision("This plan changed since you saw it. Review it again.")

    for step in PlanStep.objects.select_for_update().filter(plan=plan):
        fields = steps.get(step.index)
        if fields is None:
            continue

        step.description = fields["description"]
        step.preview = fields["preview"]
        step.status = fields["status"]
        step.blocked_reason = fields["blocked_reason"]
        step.save()

    plan.title = current_title(plan)
    plan.expires_at = timezone.now() + PLAN_TTL
    plan.revision = F("revision") + 1
    plan.save(update_fields=["title", "expires_at", "revision", "updated_at"])


async def refresh(
    plan_id, principal: SecurityContext, *, revision: int, timezone_name: str = "UTC"
) -> dict[str, Any]:
    """Run every dry run again and give the plan another 30 minutes."""

    steps = [
        step
        async for step in PlanStep.objects.filter(
            plan_id=plan_id,
            plan__created_by_id=principal.user_id,
            plan__organisation_id=principal.organisation_id,
        )
    ]
    if not steps:
        raise NotFoundError("Plan not found.")

    previews = {}
    for step in steps:
        spec = registry.get(step.tool_name)
        if spec is not None:
            previews[step.index] = await preview_step(
                spec, principal, timezone_name, step.args
            )

    await _save_refresh(plan_id, principal, revision, previews)
    return await events.publish_plan(plan_id)


# Stop ---------------------------------------------------------------------------


@atomic_core
def _cancel(plan_id, principal: SecurityContext) -> bool:
    """Cancel what hasn't started. True when the plan settled as a result."""

    plan = _mine(plan_id, principal)
    if plan.status == Plan.AWAITING_USER:
        state.move(plan, Plan.CANCELLED)
        plan.finished_at = timezone.now()
        plan.save(update_fields=["status", "finished_at", "updated_at"])
        PlanStep.objects.filter(plan=plan).update(status=Step.CANCELLED)

        return True

    if plan.status != Plan.RUNNING:
        raise PlanConflict("This plan has finished.")

    waiting = PlanStep.objects.filter(
        plan=plan, status__in=[Step.PENDING, Step.AWAITING_APPROVAL]
    )
    # Approvers stop seeing steps that won't run.
    ActionRequest.objects.filter(
        plan_step__in=waiting, status=ActionRequest.Status.PENDING_APPROVAL
    ).update(status=ActionRequest.Status.REJECTED)
    waiting.update(status=Step.CANCELLED, finished_at=timezone.now())
    _audit(plan, principal, "assistant.plan.stopped")
    steps = list(PlanStep.objects.filter(plan=plan))
    if any(step.status in {Step.RUNNING, Step.UNKNOWN} for step in steps):
        return False  # the running step finishes; the workflow then settles

    state.move(plan, state.settled_status(steps))
    plan.finished_at = timezone.now()
    plan.save(update_fields=["status", "finished_at", "updated_at"])

    return True


async def cancel(plan_id, principal: SecurityContext) -> dict[str, Any]:
    """Stop a plan: steps that haven't started won't (ASK-PLAN-25)."""

    await _cancel(plan_id, principal)
    return await events.publish_plan(plan_id)

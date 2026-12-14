"""Turn the model's write tool calls into a plan for the user (ASK-PLAN-10, 11).

The calls of one model message become the steps, in order. Each step's
arguments are checked against the tool's model and previewed by the tool's
dry run, as the user. A step that fails either is ``blocked`` with the reason;
the plan can't be approved until it's edited or left out.

Drafting is idempotent on the first call's id: a graph node runs again when
it resumes, and must find the plan it drafted rather than draft another.
"""

import hashlib
import json
from datetime import timedelta
from typing import Any

from django.db import IntegrityError
from django.utils import timezone
from pydantic import ValidationError as ArgsError

from apps.assistant.models import AssistantPlan, PlanStep
from apps.assistant.tools import registry
from apps.assistant.tools.spec import Preview, StepBlocked, ToolContext, ToolSpec
from apps.common.db import atomic_core
from apps.common.security import SecurityContext

# Undecided plans expire, so nobody approves a preview of stale data.
PLAN_TTL = timedelta(minutes=30)
MAX_STEPS = 10


class PlanTooLarge(Exception):
    """More steps than one plan may hold (ASK-PLAN-50)."""


def args_hash(args: dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(args, sort_keys=True, default=str).encode()
    ).hexdigest()


def plan_title(descriptions: list[str]) -> str:
    if not descriptions:
        return "Plan"
    if len(descriptions) == 1:
        title = descriptions[0]
    elif len(descriptions) == 2:
        title = (
            f"{descriptions[0]}, and {descriptions[1][0].lower()}{descriptions[1][1:]}"
        )
    else:
        title = f"{descriptions[0]}, and {len(descriptions) - 1} more changes"
    return title[:200]


def bad_args_reason(error: ArgsError) -> str:
    first = error.errors()[0]
    field = ".".join(str(part) for part in first.get("loc", ()))
    return f"{field or 'Details'}: {first.get('msg', 'not valid')}."


async def preview_step(
    spec: ToolSpec, principal: SecurityContext, timezone_name: str, raw: dict
) -> dict[str, Any]:
    """Validate and dry-run one call. Returns the step's fields."""

    scope = spec.scope_for(principal)
    if scope is None or spec.write is None:
        return {
            "args": raw,
            "description": spec.label,
            "preview": {},
            "status": PlanStep.Status.BLOCKED,
            "blocked_reason": "You don't have access to make this change.",
        }
    try:
        args = spec.args_model.model_validate(raw)
    except ArgsError as error:
        return {
            "args": raw,
            "description": spec.label,
            "preview": {},
            "status": PlanStep.Status.BLOCKED,
            "blocked_reason": bad_args_reason(error),
        }
    stored = args.model_dump(mode="json")
    ctx = ToolContext(principal=principal, scope=scope, timezone=timezone_name)
    try:
        preview: Preview = await spec.write.dry_run(ctx, args)
    except StepBlocked as blocked:
        return {
            "args": stored,
            "description": spec.label,
            "preview": {},
            "status": PlanStep.Status.BLOCKED,
            "blocked_reason": str(blocked),
        }
    return {
        "args": stored,
        "description": preview.description,
        "preview": {"before": preview.before, "after": preview.after},
        "status": PlanStep.Status.DRAFT,
        "blocked_reason": "",
    }


@atomic_core
def _save_plan(
    *,
    organisation_id,
    thread_id,
    user_id,
    source_call_id: str,
    rationale: str,
    steps: list[dict[str, Any]],
    origin: str = AssistantPlan.Origin.CHAT,
    source_plan_id=None,
) -> AssistantPlan:
    plan = AssistantPlan.objects.create(
        origin=origin,
        source_plan_id=source_plan_id,
        # Someone else must approve a step: the user confirms it's them first.
        needs_step_up=any(step["risk"] == PlanStep.Risk.HIGH for step in steps),
        organisation_id=organisation_id,
        thread_id=thread_id,
        created_by_id=user_id,
        source_call_id=source_call_id,
        tool_call_ids=[step["tool_call_id"] for step in steps],
        title=plan_title([step["description"] for step in steps]),
        rationale=rationale[:1000],
        expires_at=timezone.now() + PLAN_TTL,
    )
    PlanStep.objects.bulk_create(
        PlanStep(
            plan=plan,
            index=index,
            tool_name=step["tool_name"],
            tool_call_id=step["tool_call_id"],
            args=step["args"],
            args_hash=args_hash(step["args"]),
            description=step["description"],
            preview=step["preview"],
            risk=step["risk"],
            status=step["status"],
            blocked_reason=step["blocked_reason"],
            included=step.get("included", True),
        )
        for index, step in enumerate(steps)
    )
    return plan


async def draft_steps(
    principal: SecurityContext, timezone_name: str, calls: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Each call ({id, name, args}) as a step's fields, previewed as the user.
    A tool the organisation sends for approval is high-risk (ASK-PLAN-23)."""

    from apps.assistant.plans.approvals import high_risk_tools

    high = await high_risk_tools(principal.organisation_id)
    steps = []
    for call in calls:
        spec = registry.get(call["name"])
        if spec is None:
            continue
        fields = await preview_step(spec, principal, timezone_name, call["args"] or {})
        risk = spec.write.risk if spec.write else "low"
        steps.append(
            {
                **fields,
                "tool_name": spec.name,
                "tool_call_id": call["id"],
                "risk": (
                    PlanStep.Risk.HIGH
                    if spec.name in high
                    or (spec.write is not None and spec.write.approval_roles)
                    else str(risk)
                ),
            }
        )
    return steps


async def draft_plan(
    *,
    principal: SecurityContext,
    thread_id,
    timezone_name: str,
    calls: list[dict[str, Any]],
    rationale: str = "",
) -> AssistantPlan:
    """The plan for these write calls, drafting it the first time."""

    source = calls[0]["id"]
    existing = await AssistantPlan.objects.filter(
        thread_id=thread_id, source_call_id=source
    ).afirst()
    if existing is not None:
        return existing
    if len(calls) > MAX_STEPS:
        raise PlanTooLarge(f"A plan can have at most {MAX_STEPS} steps.")
    steps = await draft_steps(principal, timezone_name, calls)
    try:
        return await _save_plan(
            organisation_id=principal.organisation_id,
            thread_id=thread_id,
            user_id=principal.user_id,
            source_call_id=source,
            rationale=rationale,
            steps=steps,
        )
    except IntegrityError:
        # Another run of the same node drafted it first.
        return await AssistantPlan.objects.aget(
            thread_id=thread_id, source_call_id=source
        )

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
import re
from datetime import timedelta
from typing import Any

from django.db import IntegrityError
from django.utils import timezone
from pydantic import ValidationError as ArgsError

from apps.assistant.models import AssistantPlan, PlanStep
from apps.assistant.plans import references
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


def field_words(name: str) -> str:
    """``voice_agent_id`` reads as "voice agent" to a person."""

    words = name.removesuffix("_ids").removesuffix("_id").replace("_", " ").strip()
    return words or "a detail"


def bad_args_reason(error: ArgsError) -> str:
    """Why the step can't run, in words the user understands: never the raw
    validation text (ASK-PLAN-UX-14)."""

    first = error.errors()[0]
    location = [str(part) for part in first.get("loc", ()) if not str(part).isdigit()]
    field = field_words(location[-1]) if location else "a detail"
    kind = str(first.get("type", ""))
    if kind == "missing":
        return f"The {field} is missing. Edit this step or ask Kora to fill it in."

    if kind.startswith("uuid") or location and location[-1].endswith(("_id", "_ids")):
        return (
            f"Kora couldn't find that {field}. Ask Kora to pick an existing one, "
            "or leave this step out."
        )

    return f"The {field} isn't valid. Edit this step or ask Kora to fix it."


def model_args_error(error: ArgsError) -> str:
    """The same problem told to the model, so it can fix the call itself."""

    problems = []
    for item in error.errors()[:5]:
        field = ".".join(str(part) for part in item.get("loc", ())) or "arguments"
        problems.append(f"{field}: {item.get('msg', 'not valid')}")

    return (
        "Not proposed: the arguments are not valid ("
        + "; ".join(problems)
        + "). Fix the arguments yourself and call the tool again now: don't "
        "ask the user about these rules, only about facts only they know. "
        "Never invent ids or use placeholders: look the record up with a "
        "read tool, or ask the user. If no tool can make what's needed, say so "
        "and point the user to the right page."
    )


def args_mistakes(calls: list[dict[str, Any]]) -> dict[str, str]:
    """Calls whose arguments don't fit their tool, by call id, with what to
    tell the model. These go back to the model to fix before any plan is
    drafted, so a made-up id never reaches the user's card."""

    mistakes = {}
    for number, call in enumerate(calls, start=1):
        spec = registry.get(call["name"])
        if spec is None:
            continue

        raw = call.get("args") or {}
        later = [step for step in references.steps_used(raw) if step >= number]
        if later:
            mistakes[str(call["id"])] = (
                f"Not proposed: a step can only use what an earlier step makes, "
                f"and this is step {number} of the plan. Put step {later[0]} "
                "first, or use a real id."
            )
            continue

        try:
            spec.args_model.model_validate(references.with_placeholders(raw)[0])
        except ArgsError as error:
            mistakes[str(call["id"])] = model_args_error(error)

    return mistakes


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

    filled, placeholders = references.with_placeholders(raw)

    try:
        args = spec.args_model.model_validate(filled)
    except ArgsError as error:
        return {
            "args": raw,
            "description": spec.label,
            "preview": {},
            "status": PlanStep.Status.BLOCKED,
            "blocked_reason": bad_args_reason(error),
        }

    # Steps that use an earlier step's result keep the token until they run.
    stored = references.restore(args.model_dump(mode="json"), placeholders)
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


_MARKDOWN = re.compile(r"\*\*|`|^#+ ", re.MULTILINE)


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
        # Shown as plain text on the plan card.
        rationale=_MARKDOWN.sub("", rationale)[:1000],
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
            depends_on=step.get("depends_on", []),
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
                # Step numbers start at 1; indexes at 0.
                "depends_on": [
                    number - 1 for number in references.steps_used(call["args"] or {})
                ],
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

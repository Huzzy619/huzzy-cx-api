"""How a plan looks to its user, and how they hear about it (ASK-PLAN-32).

``plan_view`` is the one shape every surface shows: the plan card in the
thread, the ``assistant.plan.updated`` frame, "My plans" and the REST API.
Pushes go to the user's phone when a plan settles, and when one is waiting
for them while they aren't at a desk (ASK-MOB-BE-02).
"""

import logging
import re
from datetime import datetime
from typing import Any, get_args

from django.utils import timezone
from pydantic import BaseModel

from apps.assistant.models import AssistantPlan, PlanStep
from apps.assistant.plans.references import TOKEN

NAME = re.compile(r"[a-z]+(?:_[a-z]+)+")

logger = logging.getLogger(__name__)

PLAN_FRAME = "assistant.plan.updated"
AWAITING_EVENT = "assistant.plan.awaiting_you"
DONE_EVENT = "assistant.plan.done"
FAILED_EVENT = "assistant.plan.failed"
# A long message is edited in a text area rather than a one-line field.
LONG_TEXT = 200


def editable_fields(step: PlanStep) -> list[dict[str, Any]]:
    """The arguments the user may change, with how to edit each one."""

    from apps.assistant.tools import registry

    spec = registry.get(step.tool_name)
    if spec is None or spec.write is None:
        return []

    fields = []
    for name in spec.write.editable_fields:
        info = spec.args_model.model_fields.get(name)
        if info is None:
            continue

        kind = "text"

        if info.annotation is datetime or datetime in get_args(info.annotation):
            kind = "datetime"
        elif any(getattr(rule, "max_length", 0) > LONG_TEXT for rule in info.metadata):
            kind = "longtext"

        fields.append(
            {
                "name": name,
                "label": info.title or name.replace("_", " ").capitalize(),
                "type": kind,
                "value": step.args.get(name),
            }
        )

    return fields


def shown_time(text: str) -> str | None:
    """An ISO date-time as people read it, in its own offset:
    "Tue 15 Dec 2026, 09:00"."""

    if len(text) < 16 or text[4] != "-" or "T" not in text:
        return None

    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None

    return f"{moment:%a %-d %b %Y, %H:%M}"


def shown_value(value: Any) -> str:
    """One argument as a person reads it."""

    if isinstance(value, str):
        reference = TOKEN.match(value)
        if reference:
            return f"from step {reference.group(1)}"
        if NAME.fullmatch(value):
            return value.replace("_", " ")  # an option such as request_human_handoff

        return shown_time(value) or value

    if isinstance(value, bool):
        return "Yes" if value else "No"

    if (
        isinstance(value, list)
        and value
        and all(isinstance(item, dict) for item in value)
    ):
        # Workflow steps and links: one per line.
        return "\n".join(shown_part(item) for item in value)

    if isinstance(value, list):
        return ", ".join(shown_value(item) for item in value)

    if isinstance(value, dict):
        return "; ".join(
            f"{key.replace('_', ' ')}: {shown_value(item)}"
            for key, item in value.items()
        )

    return str(value)


def shown_part(item: dict[str, Any]) -> str:
    """One workflow step ("Verify the caller (verify)") or link ("verify →
    agent, when true"), else its fields."""

    if "source" in item and "target" in item:
        label = item.get("label")
        return f"{item['source']} → {item['target']}" + (
            f", when {label}" if label else ""
        )

    if "kind" in item and "label" in item:
        return f"{item['label']} ({item['kind']})"

    return shown_value(item)


def step_details(step: PlanStep) -> list[dict[str, str]]:
    """Everything the step will set, labelled, for "View plan" (ASK-PLAN-UX-12).

    Ids are left out: the description and preview already name the records.
    """

    from apps.assistant.tools import registry

    spec = registry.get(step.tool_name)
    fields = spec.args_model.model_fields if spec else {}
    details = []
    for name, value in (step.args or {}).items():
        if name.endswith(("_id", "_ids")) or value in (None, "", [], {}):
            continue

        info = fields.get(name)
        label = (info.title if info else None) or name.replace("_", " ").capitalize()
        details.append({"label": label, "value": shown_value(value)})

    return details


def readable_reason(reason: str) -> str:
    """Plans drafted before plain-word reasons kept the raw validation text."""

    if ": Input should" in reason or "Field required" in reason:
        return (
            "Some details of this step aren't valid. "
            "Ask Kora to fix it, or leave it out."
        )

    return reason


def can_undo(step: PlanStep) -> bool:
    """A done change that Undo can still reverse (ASK-PLAN-40)."""

    return bool(
        step.status == PlanStep.Status.SUCCEEDED
        and step.inverse
        and step.reverted_at is None
        and step.undo_until
        and step.undo_until > timezone.now()
    )


def step_view(step: PlanStep, waiting_for: list[str] | None = None) -> dict[str, Any]:
    from apps.assistant.tools import registry

    spec = registry.get(step.tool_name)
    return {
        "index": step.index,
        "tool": step.tool_name,
        "label": spec.label if spec else step.tool_name,
        "description": step.description,
        "before": step.preview.get("before", ""),
        "after": step.preview.get("after", ""),
        "risk": step.risk,
        "included": step.included,
        "status": step.status,
        "blocked_reason": readable_reason(step.blocked_reason),
        "details": step_details(step),
        "error_text": step.error_text,
        "depends_on": list(step.depends_on or []),
        "editable": editable_fields(step),
        # AK08: who a high-risk step waits for, and what can be undone.
        "waiting_for": waiting_for or [],
        "undoable": can_undo(step),
        "irreversible": step.status == PlanStep.Status.SUCCEEDED and not step.inverse,
        "revert_at": step.revert_at.isoformat() if step.revert_at else None,
        "reverted": step.reverted_at is not None,
    }


def is_expired(plan: AssistantPlan) -> bool:
    waiting = plan.status == AssistantPlan.Status.AWAITING_USER
    return waiting and plan.expires_at <= timezone.now()


RETRYABLE = {PlanStep.Status.FAILED, PlanStep.Status.SKIPPED}


def plan_view(
    plan: AssistantPlan,
    steps: list[PlanStep],
    waiting_for: dict[int, list[str]] | None = None,
) -> dict[str, Any]:
    """A plan and its steps in the shape the clients draw."""

    from apps.assistant.plans.state import PLAN_SETTLED

    settled = plan.status in PLAN_SETTLED
    waiting_for = waiting_for or {}

    return {
        "id": str(plan.id),
        "thread_id": str(plan.thread_id),
        # The model's first change call: the thread shows the card there.
        "source_call_id": plan.source_call_id,
        "title": plan.title,
        "rationale": plan.rationale,
        "status": plan.status,
        "revision": plan.revision,
        "created_at": plan.created_at.isoformat(),
        "expires_at": plan.expires_at.isoformat(),
        "expired": is_expired(plan),
        "finished_at": plan.finished_at.isoformat() if plan.finished_at else None,
        "origin": plan.origin,
        "source_plan_id": str(plan.source_plan_id) if plan.source_plan_id else None,
        "needs_step_up": plan.needs_step_up,
        # Partial failure: retry what failed, undo what was done (ASK-PLAN-UX-30).
        "can_retry": settled
        and plan.status != AssistantPlan.Status.REJECTED
        and any(s.included and s.status in RETRYABLE for s in steps),
        "can_undo": settled and any(can_undo(s) for s in steps),
        "steps": [step_view(step, waiting_for.get(step.index)) for step in steps],
    }


async def load_view(plan_id) -> dict[str, Any]:
    from apps.assistant.plans.approvals import approver_roles

    plan = await AssistantPlan.objects.aget(pk=plan_id)
    steps = [step async for step in PlanStep.objects.filter(plan=plan)]
    waiting_for = {
        step.index: await approver_roles(step)
        for step in steps
        if step.status == PlanStep.Status.AWAITING_APPROVAL
    }

    return plan_view(plan, steps, waiting_for)


async def publish_plan(plan_id) -> dict[str, Any]:
    """Send the plan as it is now to every tab and phone of its user."""

    from apps.routing.screen_pop import publish_workspace_frame

    view = await load_view(plan_id)
    plan = await AssistantPlan.objects.only("organisation_id", "created_by_id").aget(
        pk=plan_id
    )

    try:
        await publish_workspace_frame(
            organisation_id=plan.organisation_id,
            frame=PLAN_FRAME,
            payload=view,
            user_id=plan.created_by_id,
        )
    except Exception:  # noqa: BLE001 - the card reloads the plan on reconnect
        logger.warning("plan frame failed plan=%s", plan_id, exc_info=True)

    return view


# Pushes -------------------------------------------------------------------------


class PlanPush(BaseModel):
    event: str
    title: str
    body: str


def push_for(view: dict[str, Any]) -> PlanPush | None:
    """The push for a plan in this state, if it warrants one."""

    steps = [step for step in view["steps"] if step["included"]]
    done = sum(1 for step in steps if step["status"] == PlanStep.Status.SUCCEEDED)
    status = view["status"]
    if status == AssistantPlan.Status.AWAITING_USER:
        return PlanPush(
            event=AWAITING_EVENT,
            title="A plan is waiting for you",
            body=view["title"],
        )

    if status == AssistantPlan.Status.SUCCEEDED:
        return PlanPush(event=DONE_EVENT, title="Plan done", body=view["title"])

    if status in {
        AssistantPlan.Status.PARTIALLY_SUCCEEDED,
        AssistantPlan.Status.FAILED,
    }:
        return PlanPush(
            event=FAILED_EVENT,
            title="Plan didn't fully run",
            body=f"{view['title']}: {done} of {len(steps)} steps done.",
        )

    return None


async def push_plan(view: dict[str, Any], *, organisation_id, user_id) -> str:
    """Send the plan's push to the user's phones. A plan waiting for its
    user is pushed only when they aren't online at a desk."""

    from apps.notifications.services.delivery.push import (
        PAYLOAD_VERSION,
        STANDARD,
        PushMessage,
        _live_devices,
        _send,
    )
    from apps.notifications.services.rules.router import _user_is_online

    push = push_for(view)
    if push is None:
        return "no-push"

    if push.event == AWAITING_EVENT and await _user_is_online(
        organisation_id=organisation_id, user_id=user_id
    ):
        return "online"

    devices = await _live_devices(user_id)
    if not devices:
        return "no-device"

    message = PushMessage(
        title=push.title,
        body=push.body[:180],
        data={
            "v": str(PAYLOAD_VERSION),
            "type": push.event,
            "class": STANDARD,
            "org": str(organisation_id),
            # The plan's conversation: the card is in it.
            "route": f"kora://app/ask?thread={view['thread_id']}",
            "id_plan_id": view["id"],
            "id_thread_id": view["thread_id"],
        },
        push_class=STANDARD,
        collapse_key=f"plan:{view['id']}",
        ttl_seconds=60 * 60,
        category="PLAN",
    )

    try:
        result = await _send(devices, message)
    except Exception:  # noqa: BLE001 - the plan card has the outcome anyway
        logger.warning("plan push failed plan=%s", view["id"], exc_info=True)
        return "failed"

    return f"sent:{result.sent}"

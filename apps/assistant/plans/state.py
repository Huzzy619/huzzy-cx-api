"""The allowed status changes of plans and steps (ASK-PLAN §2).

Every status change goes through ``move`` so an impossible change (running a
rejected plan, re-running a finished step) fails loudly instead of quietly
rewriting history.
"""

from apps.assistant.models import AssistantPlan, PlanStep

Plan = AssistantPlan.Status
Step = PlanStep.Status

PLAN_MOVES: dict[str, set[str]] = {
    Plan.AWAITING_USER: {Plan.RUNNING, Plan.REJECTED, Plan.CANCELLED},
    Plan.RUNNING: {
        Plan.SUCCEEDED,
        Plan.PARTIALLY_SUCCEEDED,
        Plan.FAILED,
        Plan.CANCELLED,
    },
    # AK08: plans wait here for S11 approvers, and settled plans can be undone.
    Plan.AWAITING_APPROVAL: {Plan.RUNNING, Plan.FAILED, Plan.CANCELLED},
    # An undo plan reversed every change this plan made.
    Plan.SUCCEEDED: {Plan.UNDONE},
    Plan.PARTIALLY_SUCCEEDED: {Plan.UNDONE},
    Plan.FAILED: set(),
    Plan.REJECTED: set(),
    Plan.CANCELLED: set(),
    Plan.UNDONE: set(),
}

STEP_MOVES: dict[str, set[str]] = {
    Step.DRAFT: {Step.PENDING, Step.BLOCKED, Step.SKIPPED, Step.CANCELLED},
    Step.BLOCKED: {Step.DRAFT, Step.SKIPPED, Step.CANCELLED},
    Step.PENDING: {
        Step.RUNNING,
        Step.SKIPPED,
        Step.CANCELLED,
        Step.FAILED,
        Step.AWAITING_APPROVAL,
    },
    # AK08: a high-risk step waits for someone else's approval.
    Step.AWAITING_APPROVAL: {Step.RUNNING, Step.FAILED, Step.CANCELLED},
    # Running again after a crash: the step's key makes the second run harmless.
    Step.RUNNING: {
        Step.RUNNING,
        Step.SUCCEEDED,
        Step.FAILED,
        Step.UNKNOWN,
        Step.CANCELLED,
    },
    Step.UNKNOWN: {Step.SUCCEEDED, Step.FAILED},
    Step.SUCCEEDED: set(),
    Step.FAILED: set(),
    Step.SKIPPED: set(),
    Step.CANCELLED: set(),
}

PLAN_SETTLED = {
    Plan.SUCCEEDED,
    Plan.PARTIALLY_SUCCEEDED,
    Plan.FAILED,
    Plan.REJECTED,
    Plan.CANCELLED,
    Plan.UNDONE,
}
STEP_SETTLED = {Step.SUCCEEDED, Step.FAILED, Step.SKIPPED, Step.CANCELLED}
# Steps the workflow hasn't finished with.
STEP_OPEN = {Step.PENDING, Step.AWAITING_APPROVAL, Step.RUNNING, Step.UNKNOWN}


class InvalidMove(Exception):
    """A status change the state machine doesn't allow."""


def move(row: AssistantPlan | PlanStep, to: str) -> None:
    """Set ``row.status`` to ``to``, if that change is allowed. Doesn't save."""

    moves = PLAN_MOVES if isinstance(row, AssistantPlan) else STEP_MOVES
    if to not in moves.get(row.status, set()):
        kind = type(row).__name__
        raise InvalidMove(f"{kind} can't go from {row.status} to {to}.")

    row.status = to


def settled_status(steps: list[PlanStep]) -> str:
    """A running plan's outcome from its steps (ASK-PLAN-05)."""

    ran = [step for step in steps if step.included]
    succeeded = [step for step in ran if step.status == Step.SUCCEEDED]
    failed = [step for step in ran if step.status in {Step.FAILED, Step.UNKNOWN}]
    cancelled = [step for step in ran if step.status == Step.CANCELLED]
    if cancelled and not failed:
        return Plan.CANCELLED if not succeeded else Plan.PARTIALLY_SUCCEEDED
    if not failed:
        return Plan.SUCCEEDED

    return Plan.PARTIALLY_SUCCEEDED if succeeded else Plan.FAILED

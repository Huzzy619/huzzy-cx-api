"""Dial attempt state machine.

The status set is deliberately small and every transition is explicit.
``connected``, ``failed``, ``abandoned`` and ``completed`` may only be reached
from a provider event through reconciliation. ``unknown`` holds ambiguous
outcomes (a provider timeout, a dial that returned no call id) until a late
provider event or an operator resolves it; an unresolved ``unknown`` blocks the
number from being redialled. ``requested`` is a local staging state before the
provider is asked; ``dialing`` means the provider accepted the dial. A
``requested`` attempt whose provider outcome was never recorded goes to
``unknown``, since the provider may have dialled.
"""

from apps.campaigns.models import DialAttempt

S = DialAttempt.Status

TERMINAL_STATES = frozenset({S.COMPLETED, S.FAILED, S.ABANDONED, S.CANCELLED})

# Statuses that occupy a number or a prospective line. An open attempt on a
# contact/callback must be resolved before the number is dialled again.
OPEN_STATES = frozenset({S.REQUESTED, S.DIALING, S.CONNECTED, S.UNKNOWN})

# Actual live lines held on the provider (affects concurrency budgeting).
LIVE_STATES = frozenset({S.DIALING, S.CONNECTED})

# Live lines plus dials staged locally while the provider is being asked;
# counted against concurrency budgets so in-flight dials cannot overcommit.
HELD_STATES = LIVE_STATES | {S.REQUESTED}

ALLOWED_TRANSITIONS: dict[str, frozenset[str]] = {
    # CONNECTED and ABANDONED: the agent's report can beat the dialler's own.
    S.REQUESTED: frozenset(
        {S.DIALING, S.CONNECTED, S.ABANDONED, S.CANCELLED, S.FAILED, S.UNKNOWN}
    ),
    S.DIALING: frozenset({S.CONNECTED, S.FAILED, S.ABANDONED, S.UNKNOWN, S.CANCELLED}),
    S.CONNECTED: frozenset({S.COMPLETED, S.FAILED}),
    S.UNKNOWN: frozenset(
        {S.CONNECTED, S.FAILED, S.ABANDONED, S.COMPLETED, S.CANCELLED}
    ),
    S.COMPLETED: frozenset(),
    S.FAILED: frozenset(),
    S.ABANDONED: frozenset(),
    S.CANCELLED: frozenset(),
}


def is_transition_allowed(current: str, target: str) -> bool:
    if current == target:
        # Re-asserting the current status is an idempotent no-op.
        return True
    return target in ALLOWED_TRANSITIONS.get(current, frozenset())


def validate_transition(*, current_status: str, target_status: str) -> None:
    from apps.common.exceptions import InvalidTransitionError

    if not is_transition_allowed(current_status, target_status):
        raise InvalidTransitionError(
            f"Cannot move dial attempt from {current_status!r} to {target_status!r}.",
            current_status=current_status,
            target_status=target_status,
        )

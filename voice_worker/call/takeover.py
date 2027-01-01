"""Leave a call that a person has taken over.

The platform removes the assistant when a desk agent accepts. If that removal
fails, the assistant's own timers and tools could end the person's call, so it
also leaves by itself when the desk agent joins the room.
"""

import logging
from collections.abc import Callable
from typing import Any

logger = logging.getLogger(__name__)

# The identity the platform puts in a desk agent's join token. Supervisors who
# only listen use a different one.
DESK_AGENT_PREFIX = "softphone-"
SUPERVISOR_PREFIX = "supervisor-"
# Set by the platform on a supervisor's participant when they intervene (S26).
INTERVENTION_ATTRIBUTE = "kora.intervention"


def leave_when_a_person_joins(job: Any, *, on_takeover: Callable[[], None]) -> None:
    taken_over = False

    def _check(participant: Any) -> None:
        nonlocal taken_over

        if taken_over or not str(participant.identity).startswith(DESK_AGENT_PREFIX):
            return

        taken_over = True
        logger.info("A person joined the call; leaving it to them")
        on_takeover()
        # Shutting the job down leaves the room open for the people in it.
        job.shutdown("a person took over the call")

    def _leave(reason: str) -> None:
        nonlocal taken_over

        if taken_over:
            return

        taken_over = True
        logger.info("%s; leaving it to them", reason)
        on_takeover()
        job.shutdown("a person took over the call")

    def _attributes(_changed: Any, participant: Any) -> None:
        identity = str(participant.identity)
        attributes = getattr(participant, "attributes", None) or {}
        if identity.startswith(SUPERVISOR_PREFIX) and (
            attributes.get(INTERVENTION_ATTRIBUTE) == "takeover"
        ):
            _leave("A supervisor took over the call")

    job.room.on("participant_connected", _check)
    job.room.on("participant_attributes_changed", _attributes)

    for participant in list(job.room.remote_participants.values()):
        _check(participant)

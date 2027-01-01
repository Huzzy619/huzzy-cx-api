"""A new question sets aside the plan the conversation was waiting on.

The conversation pauses on a plan until the user approves or rejects it.
When the user asks something else instead, the AG-UI adapter would only show
the pause again and leave the question unanswered. So the plan is rejected
("set aside"), the paused step is closed with a result for each change call,
and the run answers the new question from the top of the graph.
"""

import logging
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, ToolMessage

from apps.assistant.plans import decisions
from apps.assistant.run_context import current_run
from apps.common.exceptions import KoraError

logger = logging.getLogger(__name__)

SET_ASIDE = "Not run: the user asked something else, so the plan was set aside."


def waiting_plan_id(agent_state: Any) -> str | None:
    """The plan the paused conversation is waiting on, if any."""

    for task in agent_state.tasks or ():
        for pause in getattr(task, "interrupts", None) or ():
            value = getattr(pause, "value", None)
            if isinstance(value, dict) and value.get("kind") == "plan":
                return str(value.get("plan_id"))

    return None


def asks_something_new(
    input_messages: list[Any], checkpoint: list[BaseMessage]
) -> bool:
    """The run brings a user message the conversation hasn't seen yet."""

    known = {message.id for message in checkpoint}
    last = input_messages[-1] if input_messages else None
    return bool(last is not None and last.role == "user" and last.id not in known)


def closing_messages(checkpoint: list[BaseMessage]) -> list[BaseMessage]:
    """A result for every change call still open. No reply: the plan card
    already says it was set aside, and the new question gets the answer."""

    answered = {m.tool_call_id for m in checkpoint if isinstance(m, ToolMessage)}

    calls = next(
        (
            m.tool_calls
            for m in reversed(checkpoint)
            if isinstance(m, AIMessage) and m.tool_calls
        ),
        [],
    )

    results: list[BaseMessage] = [
        ToolMessage(content=SET_ASIDE, tool_call_id=call["id"])
        for call in calls
        if call["id"] not in answered
    ]

    return results


async def set_aside_waiting_plan(graph: Any, config: Any, agent_state: Any) -> bool:
    """Reject the waiting plan and close the pause. True when it did."""

    plan_id = waiting_plan_id(agent_state)
    run = current_run()
    if plan_id is None or run is None:
        return False

    try:
        await decisions.reject(plan_id, run.principal)
    except KoraError as error:
        # Already decided elsewhere (say on another tab): close the pause anyway.
        logger.info("assistant_plan_set_aside_skipped", extra={"reason": error.message})

    checkpoint = agent_state.values.get("messages", [])
    # Written as the last node, so the paused step is done and the graph ends:
    # the next input starts from the top.
    await graph.aupdate_state(
        config, {"messages": closing_messages(checkpoint)}, as_node="compact"
    )

    return True

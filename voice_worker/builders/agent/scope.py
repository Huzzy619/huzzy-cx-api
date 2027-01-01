"""Rebuild the agent's tools and instructions when the call's scope changes.

Follows LiveKit's "update in place" pattern (``Agent.update_tools`` and
``Agent.update_instructions``) instead of a full agent handoff: a sub-agent
transfer or a successful identity check only changes the prompt and the
tool list, so there is no reason to pay for a new agent's first turn.
"""

import inspect
import logging
from typing import Any

from voice_worker.builders.agent.instructions import InstructionsBuilder
from voice_worker.builders.context import VoiceAgentContext
from voice_worker.config.constants import (
    TOOL_END_INTERACTION,
    TOOL_RECALL,
    TOOL_SWITCH_LANGUAGE,
    TOOL_TRANSFER_SUBAGENT,
)
from voice_worker.config.schemas import SubAgentConfig

logger = logging.getLogger(__name__)

# A sub-agent can always end the call, hand over to another specialist, and
# keep following the caller's language and look up their earlier conversations
# (each only if the agent has it).
ALWAYS_AVAILABLE = frozenset(
    {TOOL_TRANSFER_SUBAGENT, TOOL_END_INTERACTION, TOOL_SWITCH_LANGUAGE, TOOL_RECALL}
)


def find_sub_agent(ctx: VoiceAgentContext, name: str) -> SubAgentConfig | None:
    wanted = name.strip().lower()
    for sub in ctx.config.sub_agents or []:
        if sub.name.strip().lower() == wanted:
            return sub

    return None


def active_sub_agent(ctx: VoiceAgentContext) -> SubAgentConfig | None:
    return find_sub_agent(ctx, ctx.scope.sub_agent) if ctx.scope.sub_agent else None


def allowed_tools(ctx: VoiceAgentContext) -> list[str]:
    """The tool names the model may see now.

    Verified callers get the full list, others the pre-verification list.
    A sub-agent with its own tool list narrows that further; it never adds a
    tool the caller is not yet allowed to use.
    """

    base = (
        list(ctx.verified_tools or ctx.config.tools)
        if ctx.scope.verified
        else list(ctx.config.tools)
    )

    sub = active_sub_agent(ctx)
    if sub is not None and sub.tools:
        wanted = set(sub.tools) | ALWAYS_AVAILABLE
        base = [name for name in base if name in wanted]

    return base


def build_instructions(ctx: VoiceAgentContext) -> Any:
    sub = active_sub_agent(ctx)
    update: dict[str, Any] = {"tools": allowed_tools(ctx)}

    if sub is not None and sub.system_prompt.strip():
        update["system_prompt"] = sub.system_prompt

    return InstructionsBuilder(ctx.config.model_copy(update=update)).build()


async def _call(method: Any, value: Any) -> None:
    result = method(value)
    if inspect.isawaitable(result):
        await result


async def apply_scope(ctx: VoiceAgentContext, agent: Any) -> bool:
    """Push the current scope's tools and instructions to the live agent."""

    from voice_worker.builders.tools.functions import FunctionToolsBuilder

    update_tools = getattr(agent, "update_tools", None)
    if not callable(update_tools):
        return False

    tools = FunctionToolsBuilder(ctx, allowed=allowed_tools(ctx)).build()
    await _call(update_tools, tools)
    update_instructions = getattr(agent, "update_instructions", None)
    if callable(update_instructions):
        try:
            await _call(update_instructions, build_instructions(ctx))
        except Exception:  # noqa: BLE001
            logger.exception("Could not refresh the agent's instructions")

    return True

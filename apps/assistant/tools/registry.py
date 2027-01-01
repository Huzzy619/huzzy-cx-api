"""The one list of Ask Kora tools (ASK-TOOL-01, 10).

Tools register with ``@assistant_tool`` in ``tools/domains/``. A run sees only
the tools its user may use: a tool the user lacks is never offered to the
model, so it can't be called or even mentioned.
"""

from collections.abc import Callable
from dataclasses import dataclass
from importlib import import_module
from typing import Any

from apps.assistant.tools.spec import (
    Scope,
    ToolContext,
    ToolKind,
    ToolSpec,
    WriteContract,
)
from apps.common.security import SecurityContext

DOMAINS = (
    "core",
    "analytics",
    "interactions",
    "customers",
    "changes",
    "workforce",
    "routing",
    "live",
    "actions",
    # AK08 write tools.
    "interactions_write",
    "routing_write",
    "campaigns_write",
    # AK09: breadth.
    "campaigns",
    "voice_agents",
    "billing",
    "inbox",
    "help",
    "studio_write",
    "billing_write",
    # AK13: Kora builds AI agents and workflows.
    "workflows",
    "agent_builder",
    "workflow_builder",
    # AK18: breadth.
    "account",
)

_tools: dict[str, ToolSpec] = {}


def assistant_tool(**declaration: Any) -> Callable[[Any], Any]:
    """Register the decorated coroutine as a tool. See ``ToolSpec`` for the
    fields."""

    def register(function: Any) -> Any:
        spec = ToolSpec(function=function, **declaration)
        if spec.name in _tools:
            raise ValueError(f"Two tools are named {spec.name}.")

        _tools[spec.name] = spec
        return function

    return register


async def propose(ctx: ToolContext, args: Any) -> dict[str, Any]:
    """What the model gets back from a write tool: nothing happens until the
    user approves the plan (ASK-PLAN-01). The graph turns the call into a
    plan step before any tool runs; this answers a call that reaches the
    runner anyway, and never changes anything."""

    return {"proposed": True, "note": "Added to a plan for the user to approve."}


def register_write_tool(*, write: WriteContract, **declaration: Any) -> ToolSpec:
    """Register a write tool. Its model-facing function is always ``propose``;
    the change itself lives in ``write`` and runs only in the plan engine."""

    spec = ToolSpec(function=propose, kind=ToolKind.WRITE, write=write, **declaration)
    if spec.name in _tools:
        raise ValueError(f"Two tools are named {spec.name}.")

    _tools[spec.name] = spec
    return spec


def load() -> None:
    """Import every domain module so its tools register."""

    for domain in DOMAINS:
        import_module(f"apps.assistant.tools.domains.{domain}")


def all_tools() -> list[ToolSpec]:
    load()
    return list(_tools.values())


def get(name: str) -> ToolSpec | None:
    load()
    return _tools.get(name)


@dataclass(frozen=True)
class Permitted:
    spec: ToolSpec
    scope: Scope


def permitted(principal: SecurityContext) -> dict[str, Permitted]:
    """The tools this user may use, by name, each with its scope."""

    allowed = {}
    for spec in all_tools():
        scope = spec.scope_for(principal)
        if scope is not None:
            allowed[spec.name] = Permitted(spec, scope)

    return allowed

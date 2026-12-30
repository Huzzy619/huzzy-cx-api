"""Which tools to offer for a question: whole areas, not single tools.

Tools come first in every model request, so changing one of them loses the
discount for repeated text (``apps/ai_core/caching.py``). Kora therefore offers
the few areas a question needs, in a fixed order, and keeps them for the rest
of the conversation.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal, get_args

from apps.assistant.tools.spec import ToolKind, ToolSpec

AreaName = Literal[
    "figures",
    "conversations",
    "team",
    "campaigns",
    "ai_agents",
    "account",
    "help",
]
AREA_NAMES: tuple[AreaName, ...] = get_args(AreaName)

# More areas than this and Kora starts again with what the question needs.
MAX_AREAS = 3


@dataclass(frozen=True)
class Area:
    # What the area is for, as the router is told.
    about: str
    domains: frozenset[str]
    # Single tools from other domains that its questions also need.
    also: frozenset[str] = frozenset()


AREAS: dict[AreaName, Area] = {
    "figures": Area(
        "numbers, trends, comparisons, reports, and why a number changed",
        frozenset({"analytics", "changes"}),
        frozenset({"semantic_search_interactions"}),
    ),
    "conversations": Area(
        "past calls and chats, transcripts, quality scores, callbacks, and customers",
        frozenset({"interactions", "interactions_write", "customers"}),
    ),
    "team": Area(
        "queues, skills, teams, staff, who is available, and what is live now",
        frozenset({"workforce", "routing", "routing_write", "live"}),
    ),
    "campaigns": Area(
        "outbound campaigns",
        frozenset({"campaigns", "campaigns_write"}),
        frozenset({"create_campaign_draft", "list_voice_agents"}),
    ),
    "ai_agents": Area(
        "AI agents, their settings and tests, and workflows",
        frozenset(
            {
                "voice_agents",
                "workflows",
                "studio_write",
                "agent_builder",
                "workflow_builder",
            }
        ),
        # A new agent or workflow names the queue it hands over to.
        frozenset({"list_queues", "list_contact_centres"}),
    ),
    "account": Area(
        "plan, credits, invoices, notifications, approvals, channels, support "
        "cases, and the audit log",
        frozenset({"billing", "billing_write", "inbox", "account"}),
    ),
    "help": Area("how to use the product", frozenset({"help"})),
}
# Offered whatever the areas are, with the core tools.
ALWAYS = frozenset({"actions"})


def area_of(spec: ToolSpec) -> AreaName | None:
    """The area a tool belongs to, or None when it is always offered."""

    for name, area in AREAS.items():
        if spec.domain in area.domains:
            return name
    return None


def ordered(names: Iterable[str]) -> list[AreaName]:
    """Known areas, once each, always in the same order."""

    wanted = set(names)
    return [name for name in AREA_NAMES if name in wanted]


def widen(held: Iterable[str], needed: Iterable[str]) -> list[AreaName]:
    """The conversation's areas with the question's added, unless that is
    too many."""

    needed = ordered(needed)
    both = ordered([*held, *needed])
    return both if len(both) <= MAX_AREAS else needed


def tools_in(
    areas: Iterable[AreaName], specs: Iterable[ToolSpec], *, changes: bool
) -> list[ToolSpec]:
    """The tools of ``areas``, in the registry's order. Tools that change
    something are left out unless ``changes`` is set."""

    chosen = [AREAS[name] for name in areas]
    return [
        spec
        for spec in specs
        if (changes or spec.kind != ToolKind.WRITE)
        and (
            spec.core
            or spec.domain in ALWAYS
            or any(spec.domain in a.domains or spec.name in a.also for a in chosen)
        )
    ]

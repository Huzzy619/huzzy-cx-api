"""Plain names for what an AI agent can do, so answers never show code names.

The words match the console's (``src/lib/tool-names.ts`` in the web app).
"""

import re
from collections.abc import Callable

from apps.integrations.repositories.source import tool_definition_repository

BUILT_IN = {
    "search_approved_knowledge": "Search knowledge",
    "verify_caller_identity": "Verify the caller",
    "get_support_case": "Look up a case",
    "raise_ticket": "Raise a ticket",
    "request_human_handoff": "Hand over to a person",
    "end_interaction": "End the call",
    "transfer_to_subagent": "Pass to a specialist",
    "switch_language": "Switch language",
}


def readable(name: str) -> str:
    """ "getTransaction" and "get_transaction" become "Get transaction"."""

    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", name)
    return re.sub(r"[_-]+", " ", spaced).strip().capitalize()


async def ability_names(organisation_id) -> Callable[[str], str]:
    """The name this organisation gave each ability, else ours."""

    saved = {
        row["name"]: row["label"].strip()
        for row in await tool_definition_repository.labels(organisation_id)
    }
    return lambda name: saved.get(name) or BUILT_IN.get(name) or readable(name)

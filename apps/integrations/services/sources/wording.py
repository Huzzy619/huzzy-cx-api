"""Plain names for imported tools.

A tool keeps the code name and description its system gave it: the AI reads
those. People read ``display_name`` and ``summary``, which only a person saves.
"""

import logging
import re

from pydantic import BaseModel, Field

from apps.ai_core.chat import (
    build_chat_model,
    chat_model_configured,
    small_model_name,
    structured_model,
)
from apps.ai_core.usage import ai_job
from apps.common.base_service import BaseService
from apps.common.db import release_db_connection
from apps.common.exceptions import NotFoundError
from apps.integrations.models import ToolDefinition
from apps.integrations.repositories.source import tool_definition_repository

logger = logging.getLogger(__name__)

NAME_MAX = 80
SUMMARY_MAX = 200

_INSTRUCTIONS = """You name software functions for business people who run a call centre.

Write:
- display_name: a short action in plain English, sentence case, 2 to 5 words, such as "Freeze a card".
- summary: one sentence under 120 characters saying what it does for the caller.

Never use code names, abbreviations or technical words. Describe only what the details below say."""  # noqa: E501


class Wording(BaseModel):
    display_name: str = Field(description="Short plain action, 2 to 5 words")
    summary: str = Field(description="One plain sentence")


def readable_name(name: str) -> str:
    """``getRecentTransactions`` → ``Get recent transactions``."""

    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", name)
    spaced = re.sub(r"[_\-\s]+", " ", spaced).strip().lower()
    return spaced[:1].upper() + spaced[1:]


def _fallback(tool: ToolDefinition) -> Wording:
    described = tool.description.strip()
    return Wording(
        display_name=readable_name(tool.name)[:NAME_MAX],
        summary="" if described == tool.name else described[:SUMMARY_MAX],
    )


@ai_job("tool_wording")
async def suggest_wording(tool: ToolDefinition) -> Wording:
    """Draft wording for a person to check. Never saves, never fails."""

    if not chat_model_configured():
        return _fallback(tool)

    inputs = ", ".join((tool.input_schema or {}).get("properties") or {})
    details = (
        f"Function: {tool.name}\nDescription: {tool.description}\n"
        f"Needs: {inputs or 'nothing'}\nEffect: {tool.get_action_tier_display()}"
    )

    try:
        model = structured_model(
            build_chat_model(
                model=small_model_name(), temperature=0.2, timeout=20, effort="low"
            ),
            Wording,
        )

        await release_db_connection()
        drafted = await model.ainvoke([("system", _INSTRUCTIONS), ("human", details)])
    except Exception:  # noqa: BLE001 - a draft is optional; the fallback is usable
        logger.warning("integrations.wording_suggestion_failed", exc_info=True)
        return _fallback(tool)

    name = drafted.display_name.strip()[:NAME_MAX]
    if not name:
        return _fallback(tool)

    return Wording(display_name=name, summary=drafted.summary.strip()[:SUMMARY_MAX])


class SuggestWordingService(BaseService):
    def __init__(self, *, organisation_id, source_id, tool_id):
        self.organisation_id = organisation_id
        self.source_id = source_id
        self.tool_id = tool_id

    async def process(self, *args, **kwargs) -> Wording:
        tool = await tool_definition_repository.in_source(
            organisation_id=self.organisation_id,
            source_id=self.source_id,
            tool_id=self.tool_id,
        )
        if tool is None:
            raise NotFoundError("Tool not found.")

        return await suggest_wording(tool)


class ToolLabelsService(BaseService):
    """Saved names only: clients make any other code name readable themselves."""

    def __init__(self, organisation_id):
        self.organisation_id = organisation_id

    async def process(self, *args, **kwargs) -> list[dict[str, str]]:
        return await tool_definition_repository.labels(self.organisation_id)

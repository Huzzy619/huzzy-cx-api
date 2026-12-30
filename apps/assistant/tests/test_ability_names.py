"""Answers never show code names: lookups give Kora the console's words."""

from unittest.mock import AsyncMock, patch

import pytest

from apps.assistant.tools import ability_names
from apps.assistant.tools.domains import interactions
from apps.assistant.tools.spec import ToolContext

pytestmark = pytest.mark.unit

LABELS = "apps.assistant.tools.ability_names.tool_definition_repository.labels"


async def test_an_ability_has_its_saved_name_then_ours_then_a_readable_one():
    saved = [{"name": "getAccountSummary", "label": "Check the balance"}]
    with patch(LABELS, AsyncMock(return_value=saved)):
        name_of = await ability_names.ability_names("org")

    assert name_of("getAccountSummary") == "Check the balance"
    assert name_of("search_approved_knowledge") == "Search knowledge"
    assert name_of("getRecentTransactions") == "Get recent transactions"


async def test_what_the_agent_did_on_a_call_has_no_code_names():
    row = {
        "tool_name": "search_approved_knowledge",
        "status": "failed",
        "error_code": "identity_not_verified",
        "created_at": "2026-12-12T04:25:42Z",
    }
    with (
        patch(LABELS, AsyncMock(return_value=[])),
        patch.object(interactions, "visible_interaction", AsyncMock()),
        patch.object(
            interactions.ListInteractionToolsService,
            "process",
            AsyncMock(return_value=[row]),
        ),
    ):
        context = ToolContext(AsyncMock(organisation_id="org"), "all", "UTC")
        found = await interactions.list_interaction_tools(
            context, AsyncMock(interaction_id="call")
        )

    assert found["items"][0] | {"created_at": ""} == {
        "ability": "Search knowledge",
        "status": "failed",
        "error": "Identity not verified",
        "created_at": "",
    }

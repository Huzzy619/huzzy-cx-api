"""AK02 tool registry: who sees which tool, redaction, retrieval and the
groundedness check. No database."""

import json

import pytest
from langchain_core.messages import AIMessage

from apps.assistant.agent import make_agent
from apps.assistant.tests.fakes import (
    ScriptedModel,
    collect,
    principal,
    run_input,
    running_as,
    scripted_graph,
    stub_agent_figures,
    tool_call,
)
from apps.assistant.tools import areas, grounding, registry, retrieval
from apps.assistant.tools.access import access_note
from apps.assistant.tools.redaction import redact_result
from apps.assistant.tools.spec import Scope
from apps.common.permissions import ROLE_PERMISSIONS, permissions_for_role

pytestmark = pytest.mark.unit

ROLES = ("owner", "admin", "supervisor", "agent", "qa", "finance")


def level(role: str, tool: str) -> str:
    item = registry.permitted(principal(role)).get(tool)
    if item is None:
        return "✕"

    return "✔" if item.scope == Scope.ORGANISATION else "◐"


# research/ask-kora/01-scope.md §2, the rows AK02's tools cover, in the
# order owner, admin, supervisor, agent, qa, finance. The table says what
# the role map must produce; if a role's permissions change, this fails.
PERSONA_MATRIX = {
    # Analytics Q&A and root cause
    "analytics_summary": "✔✔✔◐✔✕",
    "analytics_escalation_reasons": "✔✔✔◐✔✕",
    # Search past interactions
    "search_interactions": "✔✔✔◐✔✕",
    "get_interaction_summary": "✔✔✔◐✔✕",
    # Transcripts and recordings in answers
    "get_transcript": "✔✔✔✕✔✕",
    # Team, presence and schedules
    "team_roster": "✔✔✔◐✔✕",
    "agent_activity_today": "✔✔✔◐✔✕",
    # Voice-agent performance
    "analytics_by_agent": "✔✔✔✕✕✕",
    "analytics_by_version": "✔✔✔✕✕✕",
}


@pytest.mark.parametrize("tool", sorted(PERSONA_MATRIX))
def test_the_persona_matrix_is_what_the_registry_produces(tool):
    produced = "".join(level(role, tool) for role in ROLES)
    assert produced == PERSONA_MATRIX[tool]


def test_finance_gets_billing_audit_and_the_tools_that_need_no_permission():
    assert set(registry.permitted(principal("finance"))) == {
        "get_current_time",
        "list_my_access",
        # A reminder for yourself; the plan still needs the writes setting.
        "create_reminder",
        # AK09: their own inbox, product help, billing and the audit log.
        "my_notifications",
        "search_help",
        "wallet_balance",
        "usage_breakdown",
        "credit_forecast",
        "invoices",
        "request_top_up",
        "audit_search",
        # AK18: the plan, the ledger and the security log, as their pages allow.
        "subscription_plan",
        "credit_history",
        "security_audit",
        # Finance approves top-ups.
        "pending_approvals",
    }


def test_every_role_in_the_role_map_is_covered():
    assert set(ROLE_PERMISSIONS) == set(ROLES)


def test_a_tool_is_hidden_from_every_role_without_its_permission():
    for spec in registry.all_tools():
        for role in ROLES:
            scopes = permissions_for_role(role)
            needs = {spec.permission, *spec.also_requires} - {None}
            own = spec.own_permission
            reachable = needs <= scopes or (
                own in scopes and set(spec.also_requires) <= scopes
            )
            assert (spec.scope_for(principal(role)) is not None) == reachable, (
                spec.name,
                role,
            )


def test_every_tool_is_documented_for_the_model_and_the_eval_set():
    """ASK-TOOL-12: a tool without examples fails CI."""

    for spec in registry.all_tools():
        assert len(spec.examples) >= 2, spec.name
        assert spec.label and spec.description, spec.name
        schema = spec.model_schema()["function"]["parameters"]
        # Identity never comes from the model (ASK-TOOL-05).
        for field in ("organisation_id", "user_id", "membership_id", "role"):
            assert field not in schema.get("properties", {}), (spec.name, field)


async def test_tool_selection_finds_the_right_tool_for_its_example_questions():
    """ASK-TOOL-11 gate: the expected tool is offered for ≥ 95% of examples."""

    specs = registry.all_tools()
    asked = found = 0
    misses = []
    for spec in specs:
        for question in spec.examples:
            asked += 1
            needed = await retrieval.areas_for(question, specs)
            chosen = {tool.name for tool in areas.tools_in(needed, specs, changes=True)}
            if spec.name in chosen:
                found += 1
            else:
                misses.append((spec.name, question))

    assert found / asked >= 0.95, misses


async def test_selection_always_offers_the_core_tools():
    specs = list(registry.all_tools())
    chosen = areas.tools_in([], specs, changes=False)
    names = {spec.name for spec in chosen}
    assert {"list_my_access", "search_interactions"} <= names
    # The time comes with every question.
    assert "get_current_time" not in names


def test_access_note_tells_an_agent_what_is_their_own_and_finance_what_is_hidden():
    agent_note = access_note(registry.permitted(principal("agent")))
    assert "own records only" in agent_note
    assert "transcripts" in agent_note.split("no access to:")[1]
    finance_note = access_note(registry.permitted(principal("finance")))
    assert "past conversations" in finance_note.split("no access to:")[1]
    # Billing is all finance can look up.
    assert "The user can see: billing and credits.\n" in finance_note


# Redaction (ASK-SEC-10)


PLANTED = {
    "customer": "Ada Obi",
    "from_number": "+2348031234567",
    "email": "ada.obi@example.com",
    "notes": "Call me on +234 803 123 4567 or write to ada.obi@example.com.",
    "cvv": "123",
    "security_answers": {"mother": "Okafor"},
    "code_hash": "abc",
    "nested": [{"pin": "4321", "text": "PIN reset done"}],
    "started_at": "2026-12-14T10:00:00+00:00",
    "id": "550e8400-e29b-41d4-a716-446655440000",
    "count": "1284",
}


def test_redaction_masks_contact_details_and_removes_secrets():
    redacted = redact_result(PLANTED)
    text = json.dumps(redacted.value)
    for secret in ("2348031234567", "803 123 4567", "ada.obi@", "Okafor", "4321"):
        assert secret not in text, secret

    for key in ("cvv", "security_answers", "code_hash", "pin"):
        assert f'"{key}"' not in text

    # Not contact details: names, dates, ids and short numbers stay.
    assert redacted.value["customer"] == "Ada Obi"
    assert redacted.value["started_at"] == PLANTED["started_at"]
    assert redacted.value["id"] == PLANTED["id"]
    assert redacted.value["count"] == "1284"
    assert redacted.value["from_number"].startswith("+234")
    assert redacted.masked == 4
    assert redacted.removed == 4


# Groundedness (ASK-ARCH-25)


def test_numbers_in_skips_dates_times_and_ids():
    text = (
        "On 2026-12-14 at 10:30, 1,284 calls (87.5%) for "
        "550e8400-e29b-41d4-a716-446655440000."
    )
    assert grounding.numbers_in(text) == ["1284", "87.5"]


def test_numbers_in_skips_written_dates():
    text = "It runs out on January 13, 2027 (13 Jan 2027, or Dec 5) at 130 a day."

    assert grounding.numbers_in(text) == ["130"]


def test_figures_from_tool_results_are_grounded_with_rounding_and_counts():
    results = [
        json.dumps(
            {
                "data": {
                    "current": {"escalated_rate": 12.46, "conversations": 1284},
                    "items": [{"a": 1}] * 14,
                    "share": 0.375,
                }
            }
        )
    ]

    answer = (
        "1,284 conversations; 12.5% escalated (12%); 14 reasons; 37.5% share; 3 queues."
    )
    assert grounding.ungrounded(answer, results) == []
    assert grounding.ungrounded("We had 1,300 conversations.", results) == ["1300"]


def _graph_agent(*replies):
    model = ScriptedModel(responses=list(replies), calls=[])
    return make_agent(scripted_graph(model)), model


async def test_an_unsupported_figure_is_regenerated_under_the_same_message_id(
    monkeypatch,
):
    stub_agent_figures(monkeypatch)

    agent, model = _graph_agent(
        tool_call("analytics_by_agent", {"period": "last_30_days"}),
        AIMessage(
            content="The billing agent handled 9,999 conversations.", id="answer-1"
        ),
        AIMessage(content="The billing agent handled 40 conversations."),
    )

    with running_as("owner") as run:
        events = await collect(
            agent.clone(), run_input("busiest agent?", thread_id="g-1")
        )

    state = await agent.graph.aget_state({"configurable": {"thread_id": "g-1"}})
    last = state.values["messages"][-1]
    assert last.content == "The billing agent handled 40 conversations."
    assert last.id == "answer-1"
    assert run.ungrounded is False
    notices = [e for e in events if e.type == "CUSTOM" and e.name == "kora.notice"]
    assert notices == []
    # The correction told the model which figure was wrong.
    assert "9999" in model.calls[-1][-1].content


async def test_an_answer_still_unsupported_after_one_retry_is_flagged(monkeypatch):
    stub_agent_figures(monkeypatch)

    agent, _ = _graph_agent(
        tool_call("analytics_by_agent", {"period": "last_30_days"}),
        AIMessage(content="The billing agent handled 9,999 conversations."),
        AIMessage(content="The billing agent handled 8,888 conversations."),
    )

    with running_as("owner") as run:
        events = await collect(
            agent.clone(), run_input("busiest agent?", thread_id="g-2")
        )

    assert run.ungrounded is True
    notices = [
        e.value for e in events if e.type == "CUSTOM" and e.name == "kora.notice"
    ]
    assert notices and notices[0]["kind"] == "unverified"

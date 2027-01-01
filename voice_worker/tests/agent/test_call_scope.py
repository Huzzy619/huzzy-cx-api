"""Sub-agents, verification, ending and handoff change what the agent can do."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from voice_worker.builders.agent.scope import allowed_tools, build_instructions
from voice_worker.builders.context import VoiceAgentContext
from voice_worker.builders.tools.functions import CALL_TRANSFERRED, FunctionToolsBuilder
from voice_worker.builders.tools.knowledge_search import search_with_status_update
from voice_worker.config.schemas import AgentConfig, EscalationConfig, SubAgentConfig

FULL = [
    "search_approved_knowledge",
    "verify_caller_identity",
    "get_support_case",
    "request_human_handoff",
    "end_interaction",
    "transfer_to_subagent",
    "getInvoice",
    "getAccount",
]
BEFORE_VERIFY = [n for n in FULL if n not in {"get_support_case", "getAccount"}]


def _spec(name):
    return {"name": name, "description": name, "parameters": {"type": "object"}}


def _context(**config):
    defaults = {
        "system_prompt": "You are the front desk.",
        "tools": BEFORE_VERIFY,
        "integration_tools": ["getInvoice", "getAccount"],
        "sub_agents": [
            SubAgentConfig(
                name="Billing",
                system_prompt="You are the billing specialist.",
                tools=["search_approved_knowledge", "getInvoice", "getAccount"],
            )
        ],
    }
    return VoiceAgentContext(
        organisation_id="org",
        voice_session_id="vs-1",
        interaction_id="ix",
        config=AgentConfig(**{**defaults, **config}),
        client=AsyncMock(),
        verified_tools=tuple(FULL),
        integration_tool_specs=[_spec("getInvoice"), _spec("getAccount")],
    )


def _names(tools):
    out = []
    for tool in tools:
        inner = getattr(tool, "tools", None)  # EndCallTool is a toolset
        for item in inner if inner is not None else [tool]:
            out.append(item.info.name)

    return out


class Agent:
    def __init__(self):
        self.tools: list = []
        self.instructions = None

    async def update_tools(self, tools):
        self.tools = tools

    async def update_instructions(self, instructions):
        self.instructions = instructions


def _run_context(agent):
    return SimpleNamespace(
        session=SimpleNamespace(current_agent=agent, say=AsyncMock())
    )


def _tool(context, name):
    (tool,) = [t for t in FunctionToolsBuilder(context).build() if name in _names([t])]
    return tool


# --- scope ------------------------------------------------------------------


def test_unverified_callers_get_the_pre_verification_tools():
    assert allowed_tools(_context()) == BEFORE_VERIFY


def test_verified_callers_get_every_tool():
    context = _context()
    context.scope.verified = True
    assert allowed_tools(context) == FULL


def test_a_sub_agent_narrows_the_tools_but_never_unlocks_any():
    context = _context()
    context.scope.sub_agent = "Billing"
    # getAccount is in Billing's list but needs a verified caller.
    assert allowed_tools(context) == [
        "search_approved_knowledge",
        "end_interaction",
        "transfer_to_subagent",
        "getInvoice",
    ]

    context.scope.verified = True
    assert "getAccount" in allowed_tools(context)


def test_the_prompt_follows_the_sub_agent_and_lists_its_tools():
    context = _context()
    context.scope.sub_agent = "Billing"
    prompt = str(build_instructions(context))
    assert "billing specialist" in prompt
    assert "front desk" not in prompt
    assert "request_human_handoff" not in prompt


# --- tools ------------------------------------------------------------------


async def test_transfer_applies_the_sub_agents_prompt_and_tools():
    context = _context()
    context.client.run_voice_tool.return_value = {
        "status": "transferred",
        "sub_agent": "Billing",
    }
    agent = Agent()
    tool = _tool(context, "transfer_to_subagent")

    result = await tool(_run_context(agent), name="billing")

    assert result["sub_agent"] == "Billing"
    assert context.scope.sub_agent == "Billing"

    assert set(_names(agent.tools)) == {
        "search_approved_knowledge",
        "end_call",
        "transfer_to_subagent",
        "getInvoice",
    }

    assert "billing specialist" in str(agent.instructions)


async def test_an_unknown_sub_agent_changes_nothing():
    context = _context()
    context.client.run_voice_tool.return_value = {"status": "failed"}
    agent = Agent()
    await _tool(context, "transfer_to_subagent")(_run_context(agent), name="Legal")
    assert context.scope.sub_agent == ""
    assert agent.tools == []


async def test_verifying_inside_a_sub_agent_keeps_its_tool_list():
    context = _context()
    context.scope.sub_agent = "Billing"
    context.client.verify_identity.return_value = {"status": "verified"}
    agent = Agent()
    await _tool(context, "verify_caller_identity")(_run_context(agent), factor="4821")
    assert context.scope.verified is True

    assert set(_names(agent.tools)) == {
        "search_approved_knowledge",
        "end_call",
        "transfer_to_subagent",
        "getInvoice",
        "getAccount",
    }


async def test_knowledge_search_names_the_active_sub_agent():
    context = _context()
    context.scope.sub_agent = "Billing"
    session = MagicMock()
    session.generate_reply = AsyncMock()
    match = {"title": "Fees", "snippet": "NGN 50", "source_id": "s", "document_id": "d"}
    context.client.search_knowledge = AsyncMock(return_value={"matches": [match]})
    found = await search_with_status_update(session, context, "invoice")
    assert context.client.search_knowledge.await_args.kwargs["sub_agent"] == "Billing"
    # The model gets the words, not our ids.
    assert found["matches"] == [{"title": "Fees", "snippet": "NGN 50"}]


async def test_ending_the_call_records_it_on_the_platform():
    context = _context()
    (toolset,) = [
        t for t in FunctionToolsBuilder(context).build() if hasattr(t, "tools")
    ]
    await toolset._on_tool_called(MagicMock())
    sent = context.client.run_voice_tool.await_args.kwargs
    assert sent["tool_name"] == "end_interaction"


# --- handoff ----------------------------------------------------------------


def _handoff_context():
    return _context(
        escalation_config=EscalationConfig(call_transfer_number="+2348000000001")
    )


async def test_a_transfer_number_is_tried_before_reserving_a_kora_agent():
    context = _handoff_context()
    tool = _tool(context, "request_human_handoff")

    with (
        patch.object(FunctionToolsBuilder, "_phone_caller", return_value="sip_+234"),
        patch.object(
            FunctionToolsBuilder, "_sip_transfer", AsyncMock(return_value=True)
        ),
    ):
        result = await tool(_run_context(Agent()), reason="wants a manager")

    assert "Transferred" in result
    context.client.request_handoff.assert_not_awaited()
    event = context.client.record_event.await_args.kwargs
    assert event["event_type"] == CALL_TRANSFERRED
    assert event["payload"]["to"] == "+2348000000001"


async def test_a_failed_transfer_falls_back_to_the_queue():
    context = _handoff_context()
    context.client.request_handoff.return_value = {"status": "AGENT_RESERVED"}
    tool = _tool(context, "request_human_handoff")

    with (
        patch.object(FunctionToolsBuilder, "_phone_caller", return_value="sip_+234"),
        patch.object(
            FunctionToolsBuilder, "_sip_transfer", AsyncMock(return_value=False)
        ),
    ):
        await tool(_run_context(Agent()), reason="x")

    context.client.request_handoff.assert_awaited_once()
    context.client.record_event.assert_not_awaited()


async def test_a_browser_caller_is_never_transferred():
    context = _handoff_context()
    context.client.request_handoff.return_value = {"status": "OVERFLOW"}
    tool = _tool(context, "request_human_handoff")
    transfer = AsyncMock()
    with patch.object(FunctionToolsBuilder, "_sip_transfer", transfer):
        await tool(_run_context(Agent()), reason="x")  # no job: no phone caller

    transfer.assert_not_awaited()
    context.client.request_handoff.assert_awaited_once()


def test_only_a_sip_participant_counts_as_the_phone_caller():
    designer = SimpleNamespace(identity="designer-7", kind=0)
    room = SimpleNamespace(remote_participants={"a": designer})
    assert (
        FunctionToolsBuilder._find_sip_participant(SimpleNamespace(room=room)) is None
    )
    caller = SimpleNamespace(identity="sip_+2348031234567", kind=0)
    room.remote_participants["b"] = caller
    assert (
        FunctionToolsBuilder._find_sip_participant(SimpleNamespace(room=room))
        == "sip_+2348031234567"
    )

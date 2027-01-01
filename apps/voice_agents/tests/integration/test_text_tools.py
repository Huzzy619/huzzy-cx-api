"""Text-mode tests (chat test and suite runs) use the agent's real tools safely."""

import json
from decimal import Decimal
from unittest.mock import AsyncMock, patch

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.utils.datastructures import MultiValueDict

from apps.actions.models import ActionRequest, HighRiskActionDefinition
from apps.ai_core.transcription import Transcript, TranscriptionFailed
from apps.common.exceptions import ValidationError
from apps.customers.models import IdentityCheck
from apps.integrations.models import IntegrationSource, ToolDefinition
from apps.integrations.services.tools import execute
from apps.integrations.services.tools.execute import run_tool_for_test
from apps.voice_agents.models import ChatTestThread
from apps.voice_agents.providers import KnowledgeMatch
from apps.voice_agents.services.testing import chat_test_files, suite_engine
from apps.voice_agents.services.testing.chat_test import _model_history, run_chat_test
from apps.voice_agents.services.testing.chat_test_files import SentFile
from apps.voice_agents.services.testing.text_tools import TextToolbox, agent_turn
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient
from testkit.factories import DEFAULT_VOICE_CONFIG
from testkit.tokens import aissue_hs256_token

pytestmark = pytest.mark.integration

SECRET = "chat-test-files-secret-32-bytes!!"

SCHEMA = {
    "type": "object",
    "properties": {"account_number": {"type": "string"}},
    "required": ["account_number"],
}


@pytest.fixture
def source(db, organisation):
    return IntegrationSource.objects.create(
        organisation=organisation,
        name="Bank",
        source_type=IntegrationSource.SourceType.OPENAPI,
        base_url="http://mockoon:3001/bank",
        status=IntegrationSource.Status.CONNECTED,
    )


async def _tool(source, name, tier, *, idv=False, hra=""):
    return await ToolDefinition.objects.acreate(
        organisation_id=source.organisation_id,
        source=source,
        name=name,
        input_schema=SCHEMA,
        http_method="GET" if tier == "read" else "POST",
        http_path=f"/{name}",
        action_tier=tier,
        status=ToolDefinition.Status.ENABLED,
        requires_idv=idv,
        hra_code=hra,
    )


async def _run(source, name, *, verified=False, params=None):
    return await run_tool_for_test(
        organisation_id=source.organisation_id,
        tool_name=name,
        parameters={"account_number": "0123"} if params is None else params,
        customer_verified=verified,
    )


# ---------------------------------------------------------------------------
# Integration tools
# ---------------------------------------------------------------------------


async def test_read_tools_call_the_real_api(source):
    await _tool(source, "getBalance", "read")

    with patch.object(
        execute,
        "_dispatch",
        AsyncMock(return_value=(200, {"balance": 10, "token": "x"})),
    ) as dispatch:
        result = await _run(source, "getBalance")

    assert dispatch.await_count == 1
    assert result["status"] == "succeeded"
    assert result["result"] == {"balance": 10}  # secrets are redacted as in a call


async def test_write_tools_are_checked_but_never_sent(source):
    await _tool(source, "freezeCard", "write")

    with patch.object(execute, "_dispatch", AsyncMock()) as dispatch:
        result = await _run(source, "freezeCard")
        bad = await _run(source, "freezeCard", params={})

    assert dispatch.await_count == 0
    assert result["status"] == "succeeded" and result["simulated"] is True

    assert bad == {
        "status": "blocked",
        "error": "invalid_parameters",
        "message": "Parameters do not match the tool schema.",
    }


async def test_high_risk_tools_open_no_real_approval(source, organisation):
    await HighRiskActionDefinition.objects.acreate(
        organisation=organisation,
        code="refund",
        maximum_amount=Decimal("500000"),
        requires_verified_customer=True,
        allow_ai_initiation=True,
    )

    await _tool(source, "requestRefund", "high_risk", hra="refund")

    with patch.object(execute, "_dispatch", AsyncMock()) as dispatch:
        unverified = await _run(source, "requestRefund")
        verified = await _run(source, "requestRefund", verified=True)

    assert unverified["error"] == "idv_required"
    assert verified["status"] == "pending_approval" and verified["simulated"] is True
    assert dispatch.await_count == 0
    assert not await ActionRequest.objects.filter(organisation=organisation).aexists()


async def test_verified_caller_lookups_never_fetch_real_data(source):
    """Test verification always passes, so it must not unlock real records."""

    await _tool(source, "getAccount", "read", idv=True)

    with patch.object(execute, "_dispatch", AsyncMock()) as dispatch:
        unverified = await _run(source, "getAccount")
        verified = await _run(source, "getAccount", verified=True)

    assert unverified["error"] == "idv_required"
    assert verified["status"] == "not_sent"
    assert dispatch.await_count == 0


async def test_disabled_tools_are_blocked(source):
    tool = await _tool(source, "getBalance", "read")
    tool.status = ToolDefinition.Status.DISABLED
    await tool.asave()
    assert (await _run(source, "getBalance"))["error"] == "tool_not_enabled"


# ---------------------------------------------------------------------------
# Platform tools and the agent loop
# ---------------------------------------------------------------------------


class Fake:
    def __init__(self, replies):
        self.replies = list(replies)
        self.seen: list[list[dict]] = []

    def bind_tools(self, tools):
        return self

    async def ainvoke(self, messages):
        self.seen.append([dict(m) for m in messages])
        return self.replies.pop(0)


def _call(tool, **args):
    return suite_engine._Msg("", [{"name": tool, "args": args}])


async def test_knowledge_search_uses_the_agents_own_sources(organisation):
    provider = AsyncMock()
    provider.search.return_value = [
        KnowledgeMatch(document_id="d", source_id="s1", title="Fees", snippet="NGN 50")
    ]
    toolbox = TextToolbox(
        organisation_id=organisation.id,
        config={"tools": ["search_approved_knowledge"], "knowledge_source_ids": ["s1"]},
    )

    with patch(
        "apps.voice_agents.providers.get_knowledge_provider", return_value=provider
    ):
        result = await toolbox.call("search_approved_knowledge", {"query": "fees"})

    assert result["matches"][0]["snippet"] == "NGN 50"
    assert provider.search.await_args.kwargs["source_ids"] == ["s1"]


async def test_tools_the_agent_does_not_have_are_refused(organisation):
    toolbox = TextToolbox(organisation_id=organisation.id, config={"tools": []})
    result = await toolbox.call("request_human_handoff", {})
    assert result == {"status": "blocked", "error": "tool_not_available"}
    assert toolbox.handoff is False


async def test_words_said_while_ending_are_the_reply(organisation):
    """They used to be dropped, and people read "I've ended the call" instead."""

    toolbox = TextToolbox(
        organisation_id=organisation.id, config={"tools": ["end_interaction"]}
    )
    farewell = "The link is on its way. Goodbye, Ada."
    agent = Fake(
        [suite_engine._Msg(farewell, [{"name": "end_interaction", "args": {}}])]
    )
    history = [{"role": "user", "content": "Thanks"}]
    turn = await agent_turn(agent, history, toolbox)
    assert turn.reply == farewell
    # Not in the history: amounts in a reply are checked against it.
    assert all(farewell != row["content"] for row in history)
    assert [row["name"] for row in turn.tool_rows] == ["end_interaction"]


async def test_ending_without_words_asks_for_a_closing_message(organisation):
    toolbox = TextToolbox(
        organisation_id=organisation.id, config={"tools": ["end_interaction"]}
    )
    agent = Fake([_call("end_interaction"), suite_engine._Msg("Goodbye, Ada.")])
    turn = await agent_turn(agent, [{"role": "user", "content": "Thanks"}], toolbox)
    assert turn.reply == "Goodbye, Ada."
    assert "closing message" in agent.seen[1][-1]["content"]


async def test_transfer_switches_to_the_sub_agents_prompt(organisation):
    config = {
        **DEFAULT_VOICE_CONFIG,
        "system_prompt": "You are the main agent.",
        "tools": ["transfer_to_subagent"],
        "sub_agents": [{"name": "Billing", "system_prompt": "You handle billing."}],
    }

    toolbox = TextToolbox(organisation_id=organisation.id, config=config)
    agent = Fake(
        [_call("transfer_to_subagent", name="Billing"), suite_engine._Msg("Hi")]
    )
    history = [{"role": "system", "content": "main"}, {"role": "user", "content": "x"}]
    turn = await agent_turn(agent, history, toolbox)
    assert turn.reply == "Hi"
    assert turn.tool_rows[0]["output"] == {
        "status": "transferred",
        "sub_agent": "Billing",
    }
    assert "You handle billing." in agent.seen[1][0]["content"]


# ---------------------------------------------------------------------------
# Chat test
# ---------------------------------------------------------------------------


@override_settings(AI_MODEL="openai:gpt-6-sol", OPENAI_API_KEY="sk-test")
async def test_chat_test_runs_tools_and_keeps_them_in_the_thread(
    db, organisation, contact_centre
):
    await IdentityCheck.objects.acreate(organisation=organisation, method="code")
    agent = await factories.VoiceAgentFactory.create(
        organisation=organisation, contact_centre=contact_centre
    )
    version = await factories.VoiceAgentVersionFactory.create(
        voice_agent=agent,
        config={"system_prompt": "Help.", "tools": ["verify_caller_identity"]},
    )

    fake = Fake(
        [
            _call("verify_caller_identity", factor="4821"),
            suite_engine._Msg("You're verified."),
            suite_engine._Msg("Your balance is safe."),
        ]
    )
    with patch.object(suite_engine, "agent_model", lambda c: fake):
        first = await run_chat_test(
            voice_agent=agent, message="Verify me", version_id=version.id
        )
        await run_chat_test(
            voice_agent=agent,
            message="Balance?",
            thread_id=first["thread_id"],
            version_id=version.id,
        )

    roles = [m["role"] for m in first["messages"]]
    assert roles == ["user", "tool", "assistant"]
    assert first["messages"][1]["output"]["status"] == "verified"
    # The second turn replays the tool call and its result to the model.
    replay = fake.seen[2]
    assert [m["role"] for m in replay] == [
        "system",
        "user",
        "assistant",
        "tool",
        "assistant",
        "user",
    ]

    assert replay[2]["tool_calls"][0]["name"] == "verify_caller_identity"
    thread = await ChatTestThread.objects.aget(thread_key=first["thread_id"])
    assert len(thread.messages) == 5


async def _chat_prompt(organisation, contact_centre, **chat) -> str:
    """The instructions the model gets for one test message."""

    agent = await factories.VoiceAgentFactory.create(
        organisation=organisation, contact_centre=contact_centre
    )
    version = await factories.VoiceAgentVersionFactory.create(
        voice_agent=agent,
        config={
            "system_prompt": "Help {{first_name}}.",
            "greeting": "Hello {{name}}, it's Kora.",
        },
    )

    fake = Fake([suite_engine._Msg("Hello.")])
    with patch.object(suite_engine, "agent_model", lambda c: fake):
        await run_chat_test(
            voice_agent=agent, message="Yes?", version_id=version.id, **chat
        )

    return fake.seen[0][0]["content"]


@override_settings(AI_MODEL="openai:gpt-6-sol", OPENAI_API_KEY="sk-test")
async def test_chat_test_knows_who_it_is_calling(db, organisation, contact_centre):
    prompt = await _chat_prompt(
        organisation, contact_centre, details={"name": "Ada Obi", "Amount Due": "5000"}
    )
    assert "Help Ada." in prompt
    assert "- amount_due: 5000" in prompt
    assert "Hello Ada Obi, it's Kora." in prompt


@override_settings(AI_MODEL="openai:gpt-6-sol", OPENAI_API_KEY="sk-test")
async def test_chat_test_without_details_leaves_no_placeholders(
    db, organisation, contact_centre
):
    prompt = await _chat_prompt(organisation, contact_centre)
    assert "{{" not in prompt
    assert "# Call context" not in prompt


PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 20


@pytest.mark.parametrize("heard", ["My meter is off", ""])
@override_settings(AI_MODEL="openai:gpt-6-sol", OPENAI_API_KEY="sk-test")
async def test_chat_test_reads_a_voice_note_and_a_photo(
    db, organisation, contact_centre, heard
):
    agent = await factories.VoiceAgentFactory.create(
        organisation=organisation, contact_centre=contact_centre
    )
    version = await factories.VoiceAgentVersionFactory.create(
        voice_agent=agent, config={"system_prompt": "Help."}
    )

    async def transcribe(**_):
        if not heard:
            raise TranscriptionFailed("nothing was said")
        return Transcript(text=heard, seconds=2)

    fake = Fake([suite_engine._Msg("I see."), suite_engine._Msg("Yes.")])

    files = [
        SentFile("note.m4a", "audio/mp4", b"sound"),
        SentFile("shot.jpg", "image/jpeg", PNG),  # mislabelled, as phones do
        SentFile("bad.png", "image/png", b"not a picture"),
        SentFile("bill.pdf", "application/pdf", b"%PDF-"),
    ]

    with (
        patch.object(suite_engine, "agent_model", lambda c: fake),
        patch.object(chat_test_files, "transcribe", transcribe),
    ):
        first = await run_chat_test(
            voice_agent=agent, message="", version_id=version.id, files=files
        )
        await run_chat_test(
            voice_agent=agent,
            message="Did you get it?",
            thread_id=first["thread_id"],
            version_id=version.id,
        )

    said, photo = fake.seen[0][-1]["content"]
    assert (f"[Voice note] {heard}" if heard else "could not be understood") in said[
        "text"
    ]
    assert "The photo could not be opened" in said["text"]
    assert "File you cannot open" in said["text"]
    assert photo["image_url"]["url"].startswith("data:image/png;base64,")
    # Follow-up questions about the photo work, as in a real chat.
    assert fake.seen[1][1]["content"] == [said, photo]
    assert first["messages"][0]["content"] == said["text"]


@override_settings(
    AI_MODEL="openai:gpt-6-sol",
    OPENAI_API_KEY="sk-test",
    AUTH_JWT_SECRET=SECRET,
    AUTH_TOKEN_SECRET=SECRET,
    AUTH_JWT_ALGORITHM="HS256",
)
async def test_the_console_sends_files_as_a_form(db, organisation, contact_centre):
    agent = await factories.VoiceAgentFactory.create(
        organisation=organisation, contact_centre=contact_centre
    )
    await factories.VoiceAgentVersionFactory.create(
        voice_agent=agent, config={"system_prompt": "Help."}
    )
    user = await factories.UserFactory.create()
    await factories.MembershipFactory.create(
        organisation=organisation, user=user, role="owner"
    )
    token = await aissue_hs256_token(
        subject=str(user.pk), organisation_id=str(organisation.id), secret=SECRET
    )
    fake = Fake([suite_engine._Msg("Nice photo.")])
    with patch.object(suite_engine, "agent_model", lambda c: fake):
        response = await AuthenticatedTestAsyncClient(token=token).post(
            f"/api/v1/{organisation.id}/voice-agents/{agent.id}/test-chat/files",
            data={"chat": json.dumps({"message": "Look"})},
            FILES=MultiValueDict(
                {"files": [SimpleUploadedFile("a.png", PNG, "image/png")]}
            ),
        )

    assert response.status_code == 200, response.json()
    assert response.json()["messages"][0]["content"] == "Look\n[Photo]"


async def test_chat_test_refuses_too_many_files(db, organisation, contact_centre):
    agent = await factories.VoiceAgentFactory.create(
        organisation=organisation, contact_centre=contact_centre
    )
    with pytest.raises(ValidationError, match="up to 4 files"):
        await run_chat_test(
            voice_agent=agent, message="", files=[SentFile("a", "image/png", PNG)] * 5
        )


def test_history_replay_groups_tool_rows():
    stored = [
        {"role": "user", "content": "hi"},
        {"role": "tool", "name": "a", "input": {}, "output": {"x": 1}, "id": "1"},
        {"role": "tool", "name": "b", "input": {}, "output": {}, "id": "2"},
        {"role": "assistant", "content": "done"},
    ]

    history = _model_history(system="s", stored=stored)
    assert [m["role"] for m in history] == [
        "system",
        "user",
        "assistant",
        "tool",
        "tool",
        "assistant",
    ]

    assert [c["id"] for c in history[2]["tool_calls"]] == ["1", "2"]


@override_settings(ANTHROPIC_API_KEY="", OPENAI_API_KEY="sk-test")
def test_an_agent_model_without_a_key_falls_back_to_the_default():
    config = {
        "pipeline": {"llm": {"provider": "anthropic", "model": "claude-sonnet-5-5"}}
    }
    assert suite_engine.agent_model_name(config) is None
    config["pipeline"]["llm"] = {"provider": "openai", "model": "gpt-6-luna"}
    assert suite_engine.agent_model_name(config) == "openai:gpt-6-luna"


async def test_a_long_tool_chain_still_ends_with_an_answer(organisation):
    """Each tool in its own round must not leave the caller without a reply."""

    toolbox = TextToolbox(
        organisation_id=organisation.id, config={"tools": ["verify_caller_identity"]}
    )
    rounds = [_call("verify_caller_identity") for _ in range(10)]
    agent = Fake([*rounds, suite_engine._Msg("All done.")])
    history = [{"role": "system", "content": "s"}, {"role": "user", "content": "x"}]
    await agent_turn(agent, history, toolbox)
    final_view = agent.seen[-1]
    # Every tool call the model made has a result before the last call.
    asked = [
        c["id"] for m in final_view if m.get("tool_calls") for c in m["tool_calls"]
    ]
    answered = [m["tool_call_id"] for m in final_view if m["role"] == "tool"]
    assert asked == answered
    assert json.loads(final_view[-1]["content"])["status"] == "skipped"


# ---------------------------------------------------------------------------
# Call scope: identity-gated tools and sub-agents
# ---------------------------------------------------------------------------


class Binding(Fake):
    """Records the tool names bound for each model call."""

    def __init__(self, replies):
        super().__init__(replies)
        self.bound: list[list[str]] = []
        self._pending: list[str] = []

    def bind_tools(self, tools):
        self._pending = [t["function"]["name"] for t in tools]
        return self

    async def ainvoke(self, messages):
        self.bound.append(self._pending)
        return await super().ainvoke(messages)


async def test_a_high_risk_tool_needs_a_verified_caller_when_its_action_does(
    source, organisation
):
    """requires_idv is off, but the refund definition requires a verified caller."""

    await HighRiskActionDefinition.objects.acreate(
        organisation=organisation,
        code="refund",
        maximum_amount=Decimal("500000"),
        requires_verified_customer=True,
        allow_ai_initiation=True,
    )

    refund = await _tool(source, "requestRefund", "high_risk", hra="refund")
    lookup = await _tool(source, "getBalance", "read")
    account = await _tool(source, "getAccount", "read", idv=True)
    needed = await execute.tools_needing_verified(
        organisation.id, [refund, lookup, account]
    )
    assert needed == {"requestRefund", "getAccount"}


async def test_tools_that_need_verification_are_hidden_until_the_caller_is_verified(
    organisation,
):
    specs = [
        {"name": "getAccount", "description": "", "parameters": {"type": "object"}},
        {"name": "getStatus", "description": "", "parameters": {"type": "object"}},
    ]
    toolbox = TextToolbox(
        organisation_id=organisation.id,
        config={"tools": ["verify_caller_identity", "get_support_case"]},
        integration_specs=specs,
        verified_only={"getAccount"},
    )

    model = Binding(
        [_call("verify_caller_identity", factor="1"), suite_engine._Msg("Done")]
    )
    history = [{"role": "system", "content": "s"}, {"role": "user", "content": "x"}]
    await agent_turn(model, history, toolbox)
    assert model.bound[0] == ["verify_caller_identity", "getStatus"]

    # Verified in round one, so round two can already use the protected tools.
    assert model.bound[1] == [
        "verify_caller_identity",
        "get_support_case",
        "getAccount",
        "getStatus",
    ]

    blocked = TextToolbox(
        organisation_id=organisation.id,
        config={"tools": []},
        integration_specs=specs,
        verified_only={"getAccount"},
    )

    assert (await blocked.call("getAccount", {}))["error"] == "tool_not_available"


MAIN_KB = "6a1f0a52-0000-4000-8000-000000000001"
BILLING_KB = "6a1f0a52-0000-4000-8000-000000000002"


async def test_a_sub_agent_gets_its_own_tools_and_knowledge(organisation):
    config = {
        **DEFAULT_VOICE_CONFIG,
        "system_prompt": "Main.",
        "tools": ["search_approved_knowledge", "request_human_handoff"],
        "knowledge_source_ids": [MAIN_KB],
        "sub_agents": [
            {
                "name": "Billing",
                "system_prompt": "You handle billing.",
                "tools": ["search_approved_knowledge", "getInvoice"],
                "knowledge_source_ids": [BILLING_KB],
            }
        ],
    }

    specs = [
        {"name": "getInvoice", "description": "", "parameters": {"type": "object"}},
        {"name": "getStatus", "description": "", "parameters": {"type": "object"}},
    ]
    toolbox = TextToolbox(
        organisation_id=organisation.id, config=config, integration_specs=specs
    )
    model = Binding(
        [_call("transfer_to_subagent", name="billing"), suite_engine._Msg("Hi")]
    )
    history = [{"role": "system", "content": "s"}, {"role": "user", "content": "x"}]
    await agent_turn(model, history, toolbox)
    assert "request_human_handoff" in model.bound[0]

    assert model.bound[1] == [
        "search_approved_knowledge",
        "transfer_to_subagent",
        "getInvoice",
    ]

    provider = AsyncMock()
    provider.search.return_value = []
    with patch(
        "apps.voice_agents.providers.get_knowledge_provider", return_value=provider
    ):
        await toolbox.call("search_approved_knowledge", {"query": "invoice"})

    assert provider.search.await_args.kwargs["source_ids"] == [BILLING_KB]


@override_settings(IDENTITY_VERIFICATION_DEMO_CODE="4242")
async def test_a_caller_number_makes_text_verification_real(organisation):
    from apps.customers.models import CustomerIdentifier
    from apps.integrations.models import SupportCase

    customer = await factories.CustomerFactory.create(organisation=organisation)
    await CustomerIdentifier.objects.acreate(
        organisation=organisation,
        customer=customer,
        identifier_type=CustomerIdentifier.Type.PHONE,
        normalized_value="+2348031234567",
    )

    await SupportCase.objects.acreate(
        organisation=organisation,
        customer=customer,
        reference="CASE-1",
        subject="Card not received",
    )

    config = {
        **DEFAULT_VOICE_CONFIG,
        "tools": ["verify_caller_identity", "get_support_case"],
    }

    def box():
        return TextToolbox(
            organisation_id=organisation.id,
            config=config,
            caller_number="+2348031234567",
        )

    wrong = box()
    assert (await wrong.call("verify_caller_identity", {"factor": "0000"}))[
        "status"
    ] == "failed"
    assert wrong.verified is False

    right = box()
    passed = await right.call("verify_caller_identity", {"factor": "4242"})
    assert passed["status"] == "verified"
    assert passed["customer_id"] == str(customer.id)
    found = await right.call("get_support_case", {"reference": "CASE-1"})
    assert found == {
        "found": True,
        "reference": "CASE-1",
        "subject": "Card not received",
        "status": "open",
    }


@override_settings(IDENTITY_VERIFICATION_DEMO_CODE="4242")
async def test_an_unknown_caller_number_is_reported_as_not_recognised(organisation):
    toolbox = TextToolbox(
        organisation_id=organisation.id,
        config={**DEFAULT_VOICE_CONFIG, "tools": ["verify_caller_identity"]},
        caller_number="+2348000000000",
    )

    result = await toolbox.call("verify_caller_identity", {"factor": "4242"})

    assert result["status"] == "not_recognised"
    assert "Do not ask for the code again" in result["message"]
    assert toolbox.verified is False


@override_settings(IDENTITY_VERIFICATION_DEMO_CODE="")
async def test_verification_being_down_is_not_reported_as_a_wrong_code(organisation):
    toolbox = TextToolbox(
        organisation_id=organisation.id,
        config={**DEFAULT_VOICE_CONFIG, "tools": ["verify_caller_identity"]},
        caller_number="+2348000000000",
    )

    result = await toolbox.call("verify_caller_identity", {"factor": "4242"})

    assert result["status"] == "unavailable"
    assert "Do not ask for the code again" in result["message"]
    assert toolbox.verified is False


async def test_a_refund_request_gives_the_agent_a_short_reference(
    source, voice_session, interaction
):
    from types import SimpleNamespace

    from apps.actions.services.approval_rows import action_summary
    from apps.actions.services.ledger import load_request
    from apps.voice_agents.tools import _handle_integration_tool

    await HighRiskActionDefinition.objects.acreate(
        organisation_id=source.organisation_id,
        code="refund",
        maximum_amount=Decimal("100000"),
        requires_verified_customer=False,
        allow_ai_initiation=True,
    )

    tool = await _tool(source, "requestRefund", "high_risk", hra="refund")
    tool.input_schema = {"type": "object"}
    await tool.asave(update_fields=["input_schema"])

    async def ask():
        return await _handle_integration_tool(
            session=voice_session,
            payload={"amount": "75000", "idempotency_key": "refund-1"},
            tool_name="requestRefund",
        )

    first, repeated = await ask(), await ask()

    row = await ActionRequest.objects.aget(interaction=interaction)
    row = await load_request(request_id=row.id, organisation_id=row.organisation_id)
    viewer = SimpleNamespace(user_id="", role="supervisor")
    shown = (await action_summary(row, viewer))["reference"]
    for result in (first, repeated):
        assert result["result"]["reference"] == shown
        assert f"Reference {shown}." in result["speech_hint"]
        assert str(row.id) not in json.dumps(result)

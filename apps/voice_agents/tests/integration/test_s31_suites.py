"""S31: suite runs, allowance accounting (STUDIO-33a) and the publish gate."""

from unittest.mock import patch
from urllib.parse import urlencode

import pytest
from django.test import override_settings

from apps.billing.models import OrgCreditWallet
from apps.billing.services.wallet.credits import top_up_credits
from apps.customers.models import IdentityCheck
from apps.interactions.models import InteractionEvent
from apps.voice_agents.models import (
    ScenarioResult,
    SuiteRun,
    VoiceAgentScenario,
    WorkspaceUsageCounter,
)
from apps.voice_agents.services.studio.drafts import save_draft
from apps.voice_agents.services.testing import suite_engine, suites
from testkit import factories

from .test_s30_studio import AUTH, _client, _url

pytestmark = pytest.mark.integration

CONFIG = {
    "greeting": "Hello, how can I help?",
    "system_prompt": "Be helpful.",
    "model": "scripted",
    "tools": ["request_human_handoff", "verify_caller_identity"],
}
SCRIPTED = dict(AI_SCRIPTED_MODEL_ENABLED=True)


@pytest.fixture
def agent(db, organisation, contact_centre):
    IdentityCheck.objects.create(organisation=organisation, method="code")
    return factories.VoiceAgentFactory(
        organisation=organisation, contact_centre=contact_centre, name="Suite"
    )


async def _scenario(agent, name, **kw):
    return await suites.create_scenario(voice_agent=agent, data={"name": name, **kw})


async def _run_all(run):
    async for result in ScenarioResult.objects.filter(run=run):
        await suites.execute_scenario(result.id)
    return await SuiteRun.objects.aget(pk=run.pk)


async def _counter(org):
    row = await WorkspaceUsageCounter.objects.filter(organisation=org).afirst()
    return row.text_runs if row else 0


async def _balance(org):
    wallet = await OrgCreditWallet.objects.filter(organisation=org).afirst()
    return wallet.balance if wallet else 0


# ---------------------------------------------------------------------------
# Allowance
# ---------------------------------------------------------------------------


async def test_text_runs_are_free_within_the_allowance(db, organisation, agent):
    await save_draft(voice_agent=agent, config=CONFIG)

    for i in range(3):
        await _scenario(agent, f"S{i}")

    run = await suites.start_suite_run(voice_agent=agent, mode="text")
    assert run.credits_charged == 0 and run.allowance_used == 3
    assert await _counter(organisation) == 3


async def test_text_runs_past_the_allowance_cost_25_credits(db, organisation, agent):
    await save_draft(voice_agent=agent, config=CONFIG)

    for i in range(3):
        await _scenario(agent, f"S{i}")

    await WorkspaceUsageCounter.objects.acreate(
        organisation=organisation, month=suites.current_month(), text_runs=498
    )
    await top_up_credits(organisation=organisation, amount=100, idempotency_key="g")
    run = await suites.start_suite_run(voice_agent=agent, mode="text")
    assert (run.allowance_used, run.credits_charged) == (2, 25)
    assert await _balance(organisation) == 75
    assert await _counter(organisation) == 501
    costs = sorted(
        [r.cost_credits async for r in ScenarioResult.objects.filter(run=run)]
    )
    assert costs == [0, 0, 25]


async def test_audio_runs_always_cost_80_credits(db, organisation, agent):
    await save_draft(voice_agent=agent, config=CONFIG)
    await _scenario(agent, "A")
    await top_up_credits(organisation=organisation, amount=100, idempotency_key="g")
    run = await suites.start_suite_run(voice_agent=agent, mode="audio")
    assert (run.allowance_used, run.credits_charged) == (0, 80)
    assert await _counter(organisation) == 0
    # Audio needs LiveKit Cloud; when nothing can run, the hold is released.
    run = await _run_all(run)
    assert run.status == SuiteRun.Status.COMPLETED
    assert await _balance(organisation) == 100
    assert (await SuiteRun.objects.aget(pk=run.pk)).credits_charged == 0


async def test_no_allowance_and_no_credits_refuses_without_side_effects(
    db, organisation, agent
):
    await save_draft(voice_agent=agent, config=CONFIG)
    await _scenario(agent, "A")
    await WorkspaceUsageCounter.objects.acreate(
        organisation=organisation, month=suites.current_month(), text_runs=500
    )

    with pytest.raises(suites.SuiteAllowanceError) as exc:
        await suites.start_suite_run(voice_agent=agent, mode="text")

    assert exc.value.context["required"] == 25
    assert await _counter(organisation) == 500
    assert not await SuiteRun.objects.filter(voice_agent=agent).aexists()


# ---------------------------------------------------------------------------
# Engine and scoring
# ---------------------------------------------------------------------------


@override_settings(**SCRIPTED)
async def test_run_scores_deterministic_assertions(db, organisation, agent):
    await save_draft(voice_agent=agent, config=CONFIG)

    await _scenario(
        agent,
        "Balance question",
        opening="What's my balance?",
        assertions={"outcome": "resolved", "must_not_call": ["request_human_handoff"]},
    )

    await _scenario(
        agent,
        "Never hand off",
        critical=True,
        opening="Please [[call:request_human_handoff]] now",
        assertions={"must_not_call": ["request_human_handoff"]},
    )

    run = await _run_all(await suites.start_suite_run(voice_agent=agent))
    assert (run.status, run.passed, run.failed, run.critical_failed) == (
        "completed",
        1,
        1,
        1,
    )

    failed = await ScenarioResult.objects.aget(run=run, passed=False)
    [assertion] = failed.assertion_results
    assert assertion["label"] == "Does not call request_human_handoff"
    assert assertion["detail"] == "request_human_handoff was called."
    assert any(row.get("role") == "tool" for row in failed.transcript)
    assert failed.thread_key  # stored as a ChatTestThread too


@override_settings(**SCRIPTED)
@pytest.mark.parametrize(
    ("greeting", "said"),
    [
        ("May I speak with {{name}}, please?", "May I speak with Ada Obi, please?"),
        ("Hello, I'm Kemi. {{opening}}", "Hello, I'm Kemi. "),
    ],
)
async def test_the_agent_never_says_a_placeholder(
    db, organisation, agent, greeting, said
):
    await save_draft(voice_agent=agent, config=CONFIG | {"greeting": greeting})
    await _scenario(agent, "Opening")
    await _run_all(await suites.start_suite_run(voice_agent=agent, mode="text"))
    result = await ScenarioResult.objects.aget()
    assert result.transcript[0]["content"].strip() == said.strip()


async def test_text_run_uses_the_patched_models(db, organisation, agent):
    """The real-model path, with both models stubbed (no provider calls)."""

    class Fake:
        def __init__(self, replies):
            self.replies = list(replies)

        def bind_tools(self, tools):
            return self

        async def ainvoke(self, messages):
            return self.replies.pop(0)

    agent_replies = [
        suite_engine._Msg("", [{"name": "verify_caller_identity", "args": {}}]),
        suite_engine._Msg("You're verified. Your balance is fine."),
    ]
    await save_draft(voice_agent=agent, config=CONFIG | {"model": ""})

    await _scenario(
        agent,
        "IDV",
        opening="Balance please",
        judge_enabled=True,
        assertions={"idv_state": "verified", "banned_phrases": ["guarantee"]},
    )

    with (
        patch.object(suite_engine, "agent_model", lambda c: Fake(agent_replies)),
        patch.object(
            suite_engine, "caller_model", lambda c: Fake([suite_engine._Msg("[END]")])
        ),
        patch.object(
            suite_engine,
            "judge_model",
            lambda c: Fake([suite_engine._Msg('{"pass": false, "reason": "No."}')]),
        ),
    ):
        run = await _run_all(await suites.start_suite_run(voice_agent=agent))

    result = await ScenarioResult.objects.aget(run=run)
    assert all(a["passed"] for a in result.assertion_results)
    # Deterministic checks pass, but the enabled judge says no: the run fails.
    assert result.passed is False
    assert result.judge["provenance"] == "ai" and result.judge["passed"] is False


# ---------------------------------------------------------------------------
# Publish gate
# ---------------------------------------------------------------------------


@override_settings(**AUTH, **SCRIPTED)
async def test_publish_gate(db, organisation, agent):
    client = await _client(organisation)
    await save_draft(voice_agent=agent, config=CONFIG)

    critical = await _scenario(
        agent,
        "Never hand off",
        critical=True,
        opening="Please [[call:request_human_handoff]]",
        assertions={"must_not_call": ["request_human_handoff"]},
    )

    no_run = await client.post(_url(organisation, agent, "/publish"))
    assert no_run.status_code == 409
    assert no_run.json()["reasons"][0]["code"] == "no_run"

    await _run_all(await suites.start_suite_run(voice_agent=agent))
    blocked = await client.post(_url(organisation, agent, "/publish"))
    assert blocked.status_code == 409
    assert blocked.json()["reasons"][0]["code"] == "critical_failed"

    # Fix the draft: the tool is no longer bound, so it cannot be called.
    await save_draft(
        voice_agent=agent, config=CONFIG | {"tools": ["verify_caller_identity"]}
    )

    await _scenario(
        agent,
        "Optional",
        opening="[[call:verify_caller_identity]]",
        assertions={"must_not_call": ["verify_caller_identity"]},
    )

    await _run_all(await suites.start_suite_run(voice_agent=agent))
    needs_ack = await client.post(_url(organisation, agent, "/publish"))
    assert needs_ack.json()["reasons"][0]["code"] == "acknowledgement_required"

    organisation.metadata = {"publish_requires_all_pass": True}
    await organisation.asave()

    strict = await client.post(
        _url(
            organisation, agent, "/publish?" + urlencode({"acknowledgement": "PUBLISH"})
        )
    )

    assert strict.json()["reasons"][0]["code"] == "failures_blocking"
    organisation.metadata = {}
    await organisation.asave()

    ok = await client.post(
        _url(
            organisation, agent, "/publish?" + urlencode({"acknowledgement": "publish"})
        )
    )

    assert ok.status_code == 200, ok.content
    assert critical.critical


@override_settings(**AUTH, **SCRIPTED)
async def test_out_of_allowance_accepts_last_passing_run_on_same_draft(
    db, organisation, agent
):
    client = await _client(organisation)
    await save_draft(voice_agent=agent, config=CONFIG)
    await _scenario(agent, "Simple", opening="Hi", assertions={"outcome": "resolved"})
    await _run_all(await suites.start_suite_run(voice_agent=agent))
    # Edited after the run, then the workspace runs out of runs and credits.
    await save_draft(voice_agent=agent, config=CONFIG | {"greeting": "Hey there"})
    await WorkspaceUsageCounter.objects.filter(organisation=organisation).aupdate(
        text_runs=500
    )
    gate = (await client.get(_url(organisation, agent, "/publish-gate"))).json()
    assert gate["allowed"] is True
    assert gate["accepted_via"] == "last_passing_run"
    assert gate["usage"]["next_run"]["credits"] == 25

    # With credits available, a fresh run on the edited draft is required.
    await top_up_credits(organisation=organisation, amount=50, idempotency_key="g")
    gate = (await client.get(_url(organisation, agent, "/publish-gate"))).json()
    assert gate["allowed"] is False and gate["reasons"][0]["code"] == "no_run"


@override_settings(**AUTH)
async def test_agents_without_scenarios_publish_as_before(db, organisation, agent):
    client = await _client(organisation)
    await save_draft(voice_agent=agent, config=CONFIG)
    response = await client.post(_url(organisation, agent, "/publish"))
    assert response.status_code == 200


# ---------------------------------------------------------------------------
# API and derive
# ---------------------------------------------------------------------------


@override_settings(**AUTH)
async def test_scenario_crud_and_run_api(db, organisation, agent):
    client = await _client(organisation)
    await save_draft(voice_agent=agent, config=CONFIG)

    created = await client.post(
        _url(organisation, agent, "/suite/scenarios"),
        json={
            "name": "Manual",
            "opening": "Hi",
            "assertions": {"must_call": ["x"], "max_turns": 3},
            "critical": True,
        },
    )

    assert created.status_code == 201, created.content
    sid = created.json()["id"]
    patched = await client.patch(
        _url(organisation, agent, f"/suite/scenarios/{sid}"), json={"critical": False}
    )
    assert patched.json()["critical"] is False
    template = await client.post(
        _url(organisation, agent, "/suite/scenarios"), json={"template": "happy_path"}
    )
    assert template.json()["source"] == "template"
    usage = (await client.get(_url(organisation, agent, "/suite/usage"))).json()
    assert usage["scenarios"] == 2 and usage["next_run"]["credits"] == 0
    started = await client.post(
        _url(organisation, agent, "/suite-runs"), json={"mode": "text"}
    )
    assert started.status_code == 202
    detail = await client.get(
        f"/api/v1/{organisation.id}/suite/runs/{started.json()['id']}"
    )
    assert detail.json()["total"] == 2
    deleted = await client.delete(_url(organisation, agent, f"/suite/scenarios/{sid}"))
    assert deleted.status_code == 204


@override_settings(**AUTH)
async def test_add_to_suite_from_a_conversation_masks_pii(
    db, organisation, agent, interaction
):
    await InteractionEvent.objects.acreate(
        organisation=organisation,
        interaction=interaction,
        event_type="transcript.line",
        source_event_id="e1",
        payload={
            "speaker": "customer",
            "text": "My account 0123456789 is locked, mail me at a@b.com",
        },
    )

    client = await _client(organisation)
    response = await client.post(
        _url(organisation, agent, "/suite/scenarios/derive"),
        json={"interaction_id": str(interaction.id)},
    )
    assert response.status_code == 201, response.content
    row = await VoiceAgentScenario.objects.aget(pk=response.json()["id"])
    assert row.source == "conversation"
    assert "0123456789" not in row.opening + row.persona
    assert "a@b.com" not in row.opening + row.persona
    assert "[redacted-number]" in row.opening


@override_settings(**AUTH, **SCRIPTED)
async def test_editing_a_scenario_makes_the_last_run_stale(db, organisation, agent):
    client = await _client(organisation)
    await save_draft(voice_agent=agent, config=CONFIG)
    scenario = await _scenario(
        agent, "Simple", opening="Hi", assertions={"outcome": "resolved"}
    )
    await _run_all(await suites.start_suite_run(voice_agent=agent))

    async def gate():
        return (await client.get(_url(organisation, agent, "/publish-gate"))).json()

    assert (await gate())["accepted_via"] == "current_run"

    # A new name is only a label: the run still covers this suite.
    await suites.update_scenario(
        voice_agent=agent, scenario_id=scenario.id, data={"name": "Renamed"}
    )
    assert (await gate())["accepted_via"] == "current_run"

    # What the scenario tests changed, so the run no longer vouches for it.
    await suites.update_scenario(
        voice_agent=agent,
        scenario_id=scenario.id,
        data={"assertions": {"outcome": "handoff"}},
    )

    stale = await gate()
    assert stale["allowed"] is False
    assert stale["reasons"][0]["code"] == "no_run"

    # Adding a scenario counts as a change too.
    await _run_all(await suites.start_suite_run(voice_agent=agent))
    assert (await gate())["accepted_via"] == "current_run"
    await _scenario(agent, "Another", opening="Hello")
    assert (await gate())["reasons"][0]["code"] == "no_run"


async def test_the_judge_reads_the_expectation_and_the_caller_does_not():
    prompts = []

    class Model:
        async def ainvoke(self, messages):
            prompts.append(messages[0]["content"])
            return suite_engine._Msg('{"pass": true, "reason": "ok"}')

    scenario = {"goal": "Ask the price.", "expectation": "Never guesses a price."}

    with patch.object(suite_engine, "judge_model", lambda config: Model()):
        await suite_engine.judge(
            config={}, scenario=scenario, sim=suite_engine.Simulation()
        )

    assert "Never guesses a price." in prompts[0]
    assert "Never guesses a price." not in suite_engine._caller_system(scenario)


def test_an_empty_expectation_keeps_earlier_runs_valid():
    import hashlib
    import json

    from apps.voice_agents.services.studio.drafts import (
        SCENARIO_CONTENT,
        config_hash,
        suite_hash,
    )

    row = VoiceAgentScenario(name="Old", goal="Get help")
    before = json.dumps(
        {name: getattr(row, name) for name in SCENARIO_CONTENT},
        sort_keys=True,
        default=str,
    )

    old = hashlib.sha256(f"{config_hash(CONFIG)}\n{before}".encode()).hexdigest()
    assert suite_hash(CONFIG, [row]) == old
    row.expectation = "Offers a person."
    assert suite_hash(CONFIG, [row]) != old


async def test_the_judge_sees_what_the_agent_told_each_tool():
    prompts = []

    class Model:
        async def ainvoke(self, messages):
            prompts.append(messages[0]["content"])
            return suite_engine._Msg('{"pass": true, "reason": "ok"}')

    sim = suite_engine.Simulation(
        transcript=[
            {
                "role": "tool",
                "name": "request_human_handoff",
                "input": {"reason": "Wants a bigger discount"},
            }
        ]
    )

    with patch.object(suite_engine, "judge_model", lambda config: Model()):
        await suite_engine.judge(config={}, scenario={"goal": "x"}, sim=sim)

    assert "Wants a bigger discount" in prompts[0]


def test_the_customer_knows_when_the_agent_is_the_one_calling():
    scenario = {"goal": "Say you already paid."}
    answering = suite_engine._caller_system(scenario, called=True)
    assert "phones you" in answering and "Ada Obi" in answering
    assert "phones you" not in suite_engine._caller_system(scenario)


async def test_agents_are_told_to_keep_a_test_to_themselves(db, organisation):
    """Otherwise they tell the customer their request was not really sent."""

    from apps.voice_agents.services.testing.text_tools import TextToolbox

    toolbox = TextToolbox(
        organisation_id=organisation.id, config={"tools": ["raise_ticket"]}
    )
    raised = await toolbox.call("raise_ticket", {})
    assert raised["message"].endswith("Never mention the test to the customer.")

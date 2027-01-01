"""Kora builds AI agents and workflows (AK13).

One plan can make an agent and then a workflow that uses it: the workflow
step names the agent with ``$step:1.voice_agent_id`` until the agent exists.
Everything is saved as a draft while the user's open pages are told to show
it; nothing is ever published.
"""

import pytest
from asgiref.sync import sync_to_async

from apps.assistant.models import AssistantPlan, AssistantThread, PlanStep
from apps.assistant.plans import decisions, drafting, execution
from apps.assistant.services.changes import building
from apps.common.permissions import permissions_for_role
from apps.common.security import SecurityContext
from apps.identity.models import OrganisationMembership
from apps.organisations.models import Organisation
from apps.voice_agents.models import VoiceAgent, VoiceAgentVersion
from apps.workflows.models import WorkflowDefinition
from apps.workflows.services import publish
from apps.workflows.services.checks.graph import blocking, issues_for
from testkit import factories

pytestmark = [pytest.mark.integration, pytest.mark.django_db(transaction=True)]

Step = PlanStep.Status


class Desk:
    def __init__(self, member, thread, queue):
        self.member = member
        self.thread = thread
        self.queue = queue

    @property
    def principal(self) -> SecurityContext:
        return SecurityContext(
            user_id=str(self.member.user_id),
            organisation_id=str(self.member.organisation_id),
            membership_id=str(self.member.id),
            role=self.member.role,
            scopes=list(permissions_for_role(self.member.role)),
        )


async def _desk() -> Desk:
    member = await factories.MembershipFactory.create(
        role=OrganisationMembership.Role.OWNER
    )
    org = await Organisation.objects.aget(pk=member.organisation_id)
    centre = await factories.ContactCentreFactory.create(organisation=org)
    queue = await factories.QueueFactory.create(
        organisation=org, contact_centre=centre, name="Collections"
    )
    thread = await AssistantThread.objects.acreate(
        organisation_id=member.organisation_id, user_id=member.user_id
    )

    return Desk(member, thread, queue)


@pytest.fixture
def frames(monkeypatch):
    """The frames sent to the user's open pages."""

    sent: list[tuple[str, dict]] = []

    async def capture(*, organisation_id, frame, payload, user_id=None, **_):
        sent.append((frame, payload))

    monkeypatch.setattr("apps.routing.screen_pop.publish_workspace_frame", capture)

    return sent


def _agent_call(desk: Desk) -> dict:
    return {
        "id": "call_agent",
        "name": "create_voice_agent_draft",
        "args": {
            "name": "Repayment reminders",
            "greeting": "Hello, this is Ada from Crestline Bank.",
            "instructions": (
                "You call customers whose loan repayment is due. Confirm who "
                "you are speaking to, remind them of the amount and date, and "
                "offer to take a promise to pay. Never threaten the customer."
            ),
            "tools": ["verify_caller_identity", "request_human_handoff"],
            "default_queue_id": str(desk.queue.id),
            "escalate_when": ["customer_asks_for_human", "payment_dispute_raised"],
            "handoff_message": "Let me get a colleague to help you.",
        },
    }


def _workflow_call(
    desk: Desk, agent_ref: str = "$step:1.voice_agent_id", **changes
) -> dict:
    args = {
        "name": "Repayment calls",
        "channel_scope": "voice",
        "steps": [
            {
                "key": "start",
                "kind": "trigger",
                "label": "Campaign call",
                "config": {"event": "campaign.dial"},
                "next": "talk",
            },
            {
                "key": "talk",
                "kind": "agent",
                "label": "Ada reminds",
                "voice_agent_id": agent_ref,
                "when_done": "done",
                "when_handoff": "person",
                "when_fallback": "person",
            },
            {
                "key": "person",
                "kind": "human",
                "label": "Collections team",
                "config": {"queue": str(desk.queue.id)},
                "next": "handed_over",
            },
            {
                "key": "done",
                "kind": "end",
                "label": "Resolved",
                "config": {"outcome": "resolved"},
            },
            {
                "key": "handed_over",
                "kind": "end",
                "label": "Handed over",
                "config": {"outcome": "escalated"},
            },
        ],
    }

    args.update(changes)
    return {"id": "call_workflow", "name": "create_workflow_draft", "args": args}


async def _draft(desk: Desk, calls: list[dict]) -> AssistantPlan:
    return await drafting.draft_plan(
        principal=desk.principal,
        thread_id=desk.thread.id,
        timezone_name="Africa/Lagos",
        calls=calls,
    )


async def _steps(plan) -> list[PlanStep]:
    return [step async for step in PlanStep.objects.filter(plan=plan).order_by("index")]


async def test_one_plan_builds_an_agent_and_the_workflow_that_uses_it(frames):
    desk = await _desk()

    plan = await _draft(desk, [_agent_call(desk), _workflow_call(desk)])

    agent_step, workflow_step = await _steps(plan)
    assert [agent_step.status, workflow_step.status] == [Step.DRAFT, Step.DRAFT]
    assert workflow_step.depends_on == [0]
    # The token waits in the step until the agent exists.
    assert workflow_step.args["steps"][1]["voice_agent_id"] == "$step:1.voice_agent_id"
    assert "Repayment reminders" in agent_step.description
    assert "5 steps" in workflow_step.description
    assert "Publish its AI agents" in workflow_step.preview["after"]

    await decisions.approve(plan.id, desk.principal, plan.revision)
    await execution.execute_plan_inline(plan.id)

    agent = await VoiceAgent.objects.aget(organisation_id=desk.member.organisation_id)
    draft = await VoiceAgentVersion.objects.aget(voice_agent=agent)
    assert agent.active_version_id is None
    assert draft.status == VoiceAgentVersion.Status.DRAFT
    assert draft.config["greeting"].startswith("Hello, this is Ada")
    assert "promise to pay" in draft.config["system_prompt"]
    assert draft.config["default_queue_id"] == str(desk.queue.id)
    assert draft.config["escalation_config"]["enable_escalation"] is True

    workflow = await WorkflowDefinition.objects.aget(
        organisation_id=desk.member.organisation_id
    )
    assert workflow.active_version_id is None
    nodes = {node["id"]: node for node in workflow.draft_json["nodes"]}
    assert list(nodes) == ["start", "talk", "person", "done", "handed_over"]
    assert nodes["talk"]["data"]["config"]["agent_version_id"] == str(draft.id)
    assert len(workflow.draft_json["edges"]) == 5
    assert nodes["talk"]["position"]["x"] > nodes["start"]["position"]["x"]
    assert not blocking(issues_for(workflow.draft_json))

    # The pages were told where to look, then shown each piece.
    shown = [payload for frame, payload in frames if frame == "assistant.building"]
    assert [item["kind"] for item in shown] == ["voice_agent", "workflow"]
    assert shown[1]["link"] == f"/app/designer/workflows/{workflow.id}"
    assert sum(frame == "voice_agent.draft.updated" for frame, _ in frames) == 2
    assert sum(frame == "workflow.draft.updated" for frame, _ in frames) == 5

    plan = await AssistantPlan.objects.aget(pk=plan.id)
    assert plan.status == AssistantPlan.Status.SUCCEEDED


async def test_a_step_cannot_use_a_later_step():
    desk = await _desk()

    mistakes = drafting.args_mistakes([_workflow_call(desk), _agent_call(desk)])

    assert "earlier step" in mistakes["call_workflow"]


async def test_a_workflow_that_breaks_the_designer_rules_goes_back_to_the_model():
    desk = await _desk()
    call = _workflow_call(desk)
    call["args"]["steps"][1].pop("when_fallback")
    call["args"]["steps"][2]["when_true"] = "done"

    mistakes = drafting.args_mistakes([_agent_call(desk), call])

    assert "needs when_fallback" in mistakes["call_workflow"]
    assert "not when_true" in mistakes["call_workflow"]
    assert "call_agent" not in mistakes


async def test_config_the_runtime_would_ignore_goes_back_to_the_model():
    desk = await _desk()
    call = _workflow_call(desk)
    person = call["args"]["steps"][2]
    person["config"] = {"team": str(desk.queue.id)}

    mistakes = drafting.args_mistakes([_agent_call(desk), call])

    assert "has config team" in mistakes["call_workflow"]
    assert "Use only: queue" in mistakes["call_workflow"]


async def test_a_step_label_is_a_few_words():
    desk = await _desk()
    call = _workflow_call(desk)
    call["args"]["steps"][1]["label"] = (
        "Ada calls and verifies identity, gives repayment info, offers promise to pay"
    )

    mistakes = drafting.args_mistakes([_agent_call(desk), call])

    assert "call_workflow" in mistakes


async def test_the_workflow_cannot_run_without_the_agent_it_uses():
    desk = await _desk()
    plan = await _draft(desk, [_agent_call(desk), _workflow_call(desk)])
    await decisions.edit_step(
        plan.id, desk.principal, index=0, revision=plan.revision, included=False
    )

    with pytest.raises(decisions.PlanConflict, match="uses what step 1 makes"):
        await decisions.approve(plan.id, desk.principal, plan.revision + 1)


async def test_changing_a_live_workflow_makes_a_draft_and_leaves_live_alone(frames):
    desk = await _desk()
    org_id = desk.member.organisation_id
    definition = await publish.create_definition(
        organisation_id=org_id,
        name="Support",
        channel_scope="any",
        draft={
            "schema_version": 1,
            "nodes": [
                {
                    "id": "start",
                    "type": "cx",
                    "position": {"x": 80, "y": 80},
                    "data": {
                        "kind": "trigger",
                        "label": "Call",
                        "config": {"event": "inbound.voice"},
                    },
                },
                {
                    "id": "done",
                    "type": "cx",
                    "position": {"x": 335, "y": 80},
                    "data": {"kind": "end", "label": "Done", "config": {}},
                },
            ],
            "edges": [{"id": "e1", "source": "start", "target": "done", "label": ""}],
        },
    )

    await publish.publish_definition(
        organisation_id=org_id, definition_id=definition.id, user_id=desk.member.user_id
    )

    call = {
        "id": "call_change",
        "name": "update_workflow_draft",
        "args": {
            "workflow_id": str(definition.id),
            "add_steps": [
                {
                    "key": "person",
                    "kind": "human",
                    "label": "Support team",
                    "config": {"queue": str(desk.queue.id)},
                    "next": "done",
                }
            ],
            "change_steps": [{"key": "start", "next": "person"}],
        },
    }

    plan = await _draft(desk, [call])
    (step,) = await _steps(plan)
    assert step.status == Step.DRAFT, step.blocked_reason
    assert "a new draft" in step.preview["after"]
    await decisions.approve(plan.id, desk.principal, plan.revision)
    await execution.execute_plan_inline(plan.id)

    definition = await WorkflowDefinition.objects.select_related("active_version").aget(
        pk=definition.id
    )
    assert definition.draft_open is True
    assert len(definition.active_version.dag_json["nodes"]) == 2

    assert [node["id"] for node in definition.draft_json["nodes"]] == [
        "start",
        "done",
        "person",
    ]

    edges = {
        (edge["source"], edge["target"]) for edge in definition.draft_json["edges"]
    }
    assert edges == {("start", "person"), ("person", "done")}
    placed = {node["id"]: node["position"] for node in definition.draft_json["nodes"]}
    assert placed["start"] == {"x": 80, "y": 80}
    assert placed["person"] != placed["done"]


async def test_changing_an_agent_shows_what_changes_and_never_publishes(frames):
    desk = await _desk()
    org = await Organisation.objects.aget(pk=desk.member.organisation_id)
    agent = await factories.VoiceAgentFactory.create(organisation=org, name="Ada")
    await factories.VoiceAgentVersionFactory.create(voice_agent=agent)

    call = {
        "id": "call_update",
        "name": "update_voice_agent_draft",
        "args": {
            "voice_agent_id": str(agent.id),
            "greeting": "Good morning, Crestline Bank.",
        },
    }

    plan = await _draft(desk, [call])
    (step,) = await _steps(plan)
    assert step.status == Step.DRAFT, step.blocked_reason
    assert "greeting" in step.description.lower()
    assert "Good morning, Crestline Bank." in step.preview["after"]
    await decisions.approve(plan.id, desk.principal, plan.revision)
    await execution.execute_plan_inline(plan.id)

    agent = await VoiceAgent.objects.aget(pk=agent.pk)
    draft = (
        await VoiceAgentVersion.objects.filter(voice_agent=agent)
        .order_by("-version")
        .afirst()
    )

    assert agent.active_version_id is None
    assert draft.config["greeting"] == "Good morning, Crestline Bank."
    assert ("voice_agent.draft.updated", {"voice_agent_id": str(agent.id)}) in frames


def test_builder_allows_exactly_the_shared_settings():
    from typing import get_args

    from apps.assistant.tools.domains import workflow_builder
    from apps.workflows.services.checks import graph

    assert workflow_builder.CONFIG_KEYS is graph.CONFIG_KEYS
    offered = set(get_args(workflow_builder.StepKind))
    assert offered == graph.KINDS - graph.UNAVAILABLE_KINDS

    for gone in ("verify {", "question {", "inbound.message"):
        assert gone not in workflow_builder.STEP_GUIDE


async def test_kora_builds_an_agent_from_a_template(frames):
    from apps.activation.models import AgentStart, AgentTemplate, AgentTemplateTest
    from apps.activation.starting_templates import add_starting_templates
    from apps.assistant.tools.domains.voice_agents import (
        TemplatesArgs,
        list_agent_templates,
    )

    await sync_to_async(add_starting_templates)(AgentTemplate, AgentTemplateTest)
    listed = await list_agent_templates(None, TemplatesArgs())
    assert "card_block" in {row["key"] for row in listed["items"]}
    one = await list_agent_templates(None, TemplatesArgs(key="card_block"))
    assert one["system_prompt"].startswith("You are the card support")

    desk = await _desk()

    call = {
        "id": "call_agent",
        "name": "create_voice_agent_draft",
        "args": {
            "name": "Card desk",
            "template_key": "card_block",
            "greeting": "Hello, Crestline cards.",
            "tools": ["switch_language"],
        },
    }

    plan = await _draft(desk, [call])
    [step] = await _steps(plan)
    assert "Card support template" in step.preview["after"]
    await decisions.approve(plan.id, desk.principal, plan.revision)
    await execution.execute_plan_inline(plan.id)

    agent = await VoiceAgent.objects.aget(organisation_id=desk.member.organisation_id)
    draft = await VoiceAgentVersion.objects.aget(voice_agent=agent)
    assert draft.config["greeting"] == "Hello, Crestline cards."
    assert draft.config["system_prompt"] == one["system_prompt"]
    assert {"verify_caller_identity", "switch_language"} <= set(draft.config["tools"])
    start = await AgentStart.objects.aget(voice_agent_id=agent.id)
    assert (start.method, start.via, start.template_key) == (
        "template",
        "ask_kora",
        "card_block",
    )


async def test_kora_needs_a_template_or_the_words_to_start(frames):
    from pydantic import ValidationError

    from apps.assistant.tools.domains.agent_builder import CreateAgentArgs

    with pytest.raises(ValidationError, match="template_key"):
        CreateAgentArgs(name="Empty")


async def test_kora_puts_a_broken_workflow_right_one_step_at_a_time(frames):
    """The reported case: a queue under the wrong name and a step that does
    nothing. Fixing either one must not be refused because of the other."""

    desk = await _desk()
    org_id = desk.member.organisation_id
    definition = await publish.create_definition(
        organisation_id=org_id,
        name="Reminders",
        channel_scope="voice",
        draft={
            "schema_version": 1,
            "nodes": [
                building.node(
                    "start", "trigger", "Start", {"event": "campaign.dial"}, (0, 0)
                ),
                building.node("check", "verify", "Check", {"method": "otp"}, (300, 0)),
                building.node(
                    "person",
                    "human",
                    "Team",
                    {"queue_id": str(desk.queue.id)},
                    (600, 0),
                ),
                building.node("done", "end", "Done", {"outcome": "resolved"}, (900, 0)),
            ],
            "edges": [
                building.edge("start", "check", ""),
                building.edge("check", "person", ""),
                building.edge("person", "done", ""),
            ],
        },
    )

    async def change(call_id, **args):
        call = {
            "id": call_id,
            "name": "update_workflow_draft",
            "args": {"workflow_id": str(definition.id), **args},
        }

        plan = await _draft(desk, [call])
        (step,) = await _steps(plan)
        assert step.status == Step.DRAFT, step.blocked_reason
        await decisions.approve(plan.id, desk.principal, plan.revision)
        await execution.execute_plan_inline(plan.id)

        return step.preview["after"]

    after = await change(
        "call_queue",
        change_steps=[{"key": "person", "config": {"queue": str(desk.queue.id)}}],
    )
    assert "Problems left to fix: 1." in after

    after = await change(
        "call_remove",
        remove_steps=["check"],
        change_steps=[{"key": "start", "next": "person"}],
    )

    assert "Problems left" not in after

    row = await WorkflowDefinition.objects.aget(pk=definition.id)
    found = await publish.check_document(
        organisation_id=org_id, document=row.draft_json
    )
    assert [item for item in found if item["severity"] == "error"] == []
    (person,) = [n for n in row.draft_json["nodes"] if n["id"] == "person"]
    assert person["data"]["config"] == {"queue": str(desk.queue.id)}

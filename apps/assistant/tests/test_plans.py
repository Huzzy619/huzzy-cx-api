"""Action plans (AK07): drafting, decisions, execution and the graph's pause.

Nothing a write tool does happens before approval; approval names the
revision the user saw; steps run once, as the user, with their access as it
is when the step runs.
"""

import uuid
from dataclasses import replace
from datetime import timedelta

import pytest
from django.utils import timezone
from langchain_core.messages import AIMessage

from apps.assistant.agent import make_agent
from apps.assistant.models import (
    AssistantPlan,
    AssistantReminder,
    AssistantSettings,
    AssistantThread,
    PlanStep,
)
from apps.assistant.plans import decisions, drafting, execution, state
from apps.assistant.plans.events import push_for
from apps.assistant.run_context import RunContext, set_current_run
from apps.assistant.tests.fakes import (
    ScriptedModel,
    collect,
    route_to,
    run_input,
    scripted_graph,
)
from apps.assistant.tools import registry
from apps.assistant.tools.spec import ToolKind
from apps.audit.models import AuditEvent
from apps.common.permissions import permissions_for_role
from apps.common.security import SecurityContext
from apps.identity.models import OrganisationMembership
from apps.notifications.models import NotificationInboxItem
from apps.organisations.models import Organisation
from testkit import factories

pytestmark = [pytest.mark.integration, pytest.mark.django_db(transaction=True)]

Plan = AssistantPlan.Status
Step = PlanStep.Status


class Team:
    """An owner with two teammates, Ngozi and Tunde."""

    def __init__(self, member, ngozi, tunde, thread):
        self.member = member
        self.ngozi = ngozi
        self.tunde = tunde
        self.thread = thread

    @property
    def principal(self) -> SecurityContext:
        return SecurityContext(
            user_id=str(self.member.user_id),
            organisation_id=str(self.member.organisation_id),
            membership_id=str(self.member.id),
            role=self.member.role,
            scopes=list(permissions_for_role(self.member.role)),
        )


async def _team(role=OrganisationMembership.Role.OWNER) -> Team:
    member = await factories.MembershipFactory.create(role=role)
    org = await Organisation.objects.aget(pk=member.organisation_id)
    ngozi = await factories.AgentProfileFactory.create(
        organisation=org,
        user=await factories.UserFactory.create(full_name="Ngozi Adebayo"),
    )
    tunde = await factories.AgentProfileFactory.create(
        organisation=org,
        user=await factories.UserFactory.create(full_name="Tunde Bello"),
    )
    thread = await AssistantThread.objects.acreate(
        organisation_id=member.organisation_id, user_id=member.user_id
    )

    return Team(member, ngozi, tunde, thread)


def _calls(team: Team, *, remind_at=None, message="You're covering Billing until 3pm."):
    remind_at = remind_at or (timezone.now() + timedelta(hours=2))
    return [
        {
            "id": "call_notify",
            "name": "notify_user",
            "args": {
                "agent_ids": [str(team.ngozi.id), str(team.tunde.id)],
                "message": message,
            },
        },
        {
            "id": "call_remind",
            "name": "create_reminder",
            "args": {"text": "Review Billing", "remind_at": remind_at.isoformat()},
        },
    ]


async def _draft(team: Team, **options) -> AssistantPlan:
    return await drafting.draft_plan(
        principal=team.principal,
        thread_id=team.thread.id,
        timezone_name="Africa/Lagos",
        calls=_calls(team, **options),
        rationale="Billing is busy.",
    )


async def _steps(plan) -> list[PlanStep]:
    return [step async for step in PlanStep.objects.filter(plan=plan)]


async def _messages(team: Team) -> int:
    return await NotificationInboxItem.objects.filter(
        organisation_id=team.member.organisation_id,
        payload__event_type="assistant.teammate_message",
    ).acount()


# The model-facing functions ----------------------------------------------------------


async def test_every_write_tools_model_facing_function_changes_nothing():
    """DoD: the only path to a change is an approved plan."""

    team = await _team()
    writes = [spec for spec in registry.all_tools() if spec.kind == ToolKind.WRITE]
    assert {spec.name for spec in writes} >= {"notify_user", "create_reminder"}

    for spec in writes:
        result = await spec.function(None, None)  # type: ignore[arg-type]
        assert result["proposed"] is True

    assert await _messages(team) == 0
    assert await AssistantReminder.objects.acount() == 0


# Drafting -------------------------------------------------------------------------


async def test_drafting_previews_each_step_from_code_and_changes_nothing():
    team = await _team()

    plan = await _draft(team)

    steps = await _steps(plan)
    assert [step.tool_name for step in steps] == ["notify_user", "create_reminder"]
    assert steps[0].description == "Message Ngozi Adebayo and Tunde Bello"
    assert steps[0].preview["after"] == "You're covering Billing until 3pm."
    assert steps[1].description.startswith("Remind you at ")
    assert all(step.status == Step.DRAFT for step in steps)
    assert plan.status == Plan.AWAITING_USER
    assert plan.expires_at > timezone.now() + timedelta(minutes=29)
    assert await _messages(team) == 0
    assert await AssistantReminder.objects.acount() == 0


async def test_drafting_the_same_calls_again_finds_the_same_plan():
    team = await _team()

    first = await _draft(team)
    second = await _draft(team)

    assert first.id == second.id
    assert await AssistantPlan.objects.acount() == 1


async def test_a_step_whose_dry_run_fails_is_blocked_with_the_reason():
    team = await _team()

    plan = await _draft(team, remind_at=timezone.now() - timedelta(hours=1))

    reminder = (await _steps(plan))[1]
    assert reminder.status == Step.BLOCKED
    assert "passed" in reminder.blocked_reason

    with pytest.raises(decisions.PlanConflict):
        await decisions.approve(plan.id, team.principal, plan.revision)


async def test_someone_outside_the_organisation_blocks_the_message_step():
    team = await _team()
    stranger = await factories.AgentProfileFactory.create()
    calls = _calls(team)
    calls[0]["args"]["agent_ids"] = [str(stranger.id)]

    plan = await drafting.draft_plan(
        principal=team.principal,
        thread_id=team.thread.id,
        timezone_name="UTC",
        calls=calls,
    )

    step = (await _steps(plan))[0]
    assert step.status == Step.BLOCKED
    assert "organisation" in step.blocked_reason


async def test_more_than_ten_steps_is_refused():
    team = await _team()
    calls = [{**_calls(team)[1], "id": f"call_{n}"} for n in range(11)]

    with pytest.raises(drafting.PlanTooLarge):
        await drafting.draft_plan(
            principal=team.principal,
            thread_id=team.thread.id,
            timezone_name="UTC",
            calls=calls,
        )


# Decisions ------------------------------------------------------------------------


async def test_only_editable_fields_change_and_a_stale_revision_is_refused():
    team = await _team()
    plan = await _draft(team)

    with pytest.raises(decisions.PlanConflict):
        await decisions.edit_step(
            plan.id,
            team.principal,
            index=0,
            revision=1,
            changes={"agent_ids": [str(team.ngozi.id)]},
        )

    view = await decisions.edit_step(
        plan.id, team.principal, index=0, revision=1, changes={"message": "Thanks!"}
    )

    assert view["revision"] == 2
    assert view["steps"][0]["after"] == "Thanks!"

    with pytest.raises(decisions.StaleRevision):
        await decisions.approve(plan.id, team.principal, 1)

    with pytest.raises(decisions.StaleRevision):
        await decisions.edit_step(
            plan.id, team.principal, index=0, revision=1, included=False
        )


async def test_leaving_a_step_out_updates_the_title():
    team = await _team()
    plan = await _draft(team)
    assert "and" in plan.title

    view = await decisions.edit_step(
        plan.id, team.principal, index=0, revision=1, included=False
    )

    assert view["title"].startswith("Remind you at")
    assert "Message" not in view["title"]


async def test_an_expired_plan_is_refused_until_refreshed():
    team = await _team()
    plan = await _draft(team)
    await AssistantPlan.objects.filter(pk=plan.id).aupdate(
        expires_at=timezone.now() - timedelta(minutes=1)
    )

    with pytest.raises(decisions.PlanExpired):
        await decisions.approve(plan.id, team.principal, 1)

    view = await decisions.refresh(plan.id, team.principal, revision=1)

    assert view["expired"] is False
    assert view["revision"] == 2
    await decisions.approve(plan.id, team.principal, 2)


async def test_approval_needs_the_organisation_setting_and_a_writing_role():
    team = await _team()
    plan = await _draft(team)
    await AssistantSettings.objects.acreate(
        organisation_id=team.member.organisation_id, writes_enabled=False
    )

    with pytest.raises(decisions.PermissionDeniedError):
        await decisions.approve(plan.id, team.principal, 1)

    await AssistantSettings.objects.filter(
        organisation_id=team.member.organisation_id
    ).aupdate(writes_enabled=True, write_roles=["admin"])

    with pytest.raises(decisions.PermissionDeniedError):
        await decisions.approve(plan.id, team.principal, 1)


async def test_someone_else_cannot_decide_my_plan():
    team = await _team()
    plan = await _draft(team)
    other = await factories.MembershipFactory.create(
        organisation_id=team.member.organisation_id,
        role=OrganisationMembership.Role.OWNER,
    )
    intruder = SecurityContext(
        user_id=str(other.user_id),
        organisation_id=str(other.organisation_id),
        membership_id=str(other.id),
        role="owner",
        scopes=list(permissions_for_role("owner")),
    )

    with pytest.raises(decisions.NotFoundError):
        await decisions.approve(plan.id, intruder, 1)


# Execution ------------------------------------------------------------------------


async def test_an_approved_plan_runs_each_step_once_with_audit():
    team = await _team()
    plan = await _draft(team)

    await decisions.approve(plan.id, team.principal, 1)
    await execution.execute_plan_inline(plan.id)

    # The worker died after the steps and the workflow ran them again.
    for step in await _steps(plan):
        await PlanStep.objects.filter(pk=step.pk).aupdate(status=Step.RUNNING)

    await AssistantPlan.objects.filter(pk=plan.id).aupdate(status=Plan.RUNNING)
    await execution.execute_plan_inline(plan.id)

    plan = await AssistantPlan.objects.aget(pk=plan.id)
    assert plan.status == Plan.SUCCEEDED
    assert await _messages(team) == 2
    assert await AssistantReminder.objects.acount() == 1

    audits = [
        event
        async for event in AuditEvent.objects.filter(
            resource_id=str(plan.id), action__startswith="assistant.step."
        )
    ]

    assert audits and all(event.metadata["via"] == "ask_kora" for event in audits)


async def test_a_permission_lost_after_approval_fails_the_step():
    team = await _team()
    plan = await _draft(team)
    await decisions.approve(plan.id, team.principal, 1)
    await OrganisationMembership.objects.filter(pk=team.member.pk).aupdate(
        role=OrganisationMembership.Role.AGENT
    )

    await execution.execute_plan_inline(plan.id)

    steps = await _steps(plan)
    assert {step.error_code for step in steps} == {execution.PERMISSION_REVOKED}
    assert (await AssistantPlan.objects.aget(pk=plan.id)).status == Plan.FAILED
    assert await _messages(team) == 0


async def test_stop_cancels_pending_steps_and_keeps_done_ones():
    team = await _team()
    plan = await _draft(team)
    await decisions.approve(plan.id, team.principal, 1)
    await execution.run_step(plan.id, 0)

    view = await decisions.cancel(plan.id, team.principal)
    await execution.execute_plan_inline(plan.id)

    assert [step["status"] for step in view["steps"]] == [
        Step.SUCCEEDED,
        Step.CANCELLED,
    ]
    assert view["status"] == Plan.PARTIALLY_SUCCEEDED
    assert await AssistantReminder.objects.acount() == 0


async def test_a_step_left_out_is_skipped():
    team = await _team()
    plan = await _draft(team)
    await decisions.edit_step(
        plan.id, team.principal, index=1, revision=1, included=False
    )

    await decisions.approve(plan.id, team.principal, 2)
    await execution.execute_plan_inline(plan.id)

    steps = await _steps(plan)
    assert [step.status for step in steps] == [Step.SUCCEEDED, Step.SKIPPED]
    assert (await AssistantPlan.objects.aget(pk=plan.id)).status == Plan.SUCCEEDED


async def test_an_unclear_outcome_is_checked_before_anything_runs_again(monkeypatch):
    team = await _team()
    plan = await _draft(team)
    await decisions.approve(plan.id, team.principal, 1)
    real_get = registry.get
    spec = real_get("create_reminder")
    assert spec is not None and spec.write is not None
    real_execute = spec.write.execute

    async def made_it_then_timed_out(ctx, args, key):
        await real_execute(ctx, args, key)
        raise TimeoutError("no reply")

    flaky = replace(spec, write=replace(spec.write, execute=made_it_then_timed_out))
    monkeypatch.setattr(
        registry, "get", lambda name: flaky if name == spec.name else real_get(name)
    )

    await execution.execute_plan_inline(plan.id)

    reminder = (await _steps(plan))[1]
    assert reminder.status == Step.SUCCEEDED
    assert await AssistantReminder.objects.acount() == 1


async def test_reminders_are_delivered_once_when_due():
    from apps.assistant.services.personal.reminders import deliver_due_reminders

    team = await _team()
    await AssistantReminder.objects.acreate(
        organisation_id=team.member.organisation_id,
        user_id=team.member.user_id,
        text="Review Billing",
        remind_at=timezone.now() - timedelta(seconds=1),
        idempotency_key="k1",
    )

    assert await deliver_due_reminders() == 1
    assert await deliver_due_reminders() == 0


# State and pushes -----------------------------------------------------------------


def test_impossible_moves_fail_loudly():
    step = PlanStep(status=Step.SUCCEEDED)

    with pytest.raises(state.InvalidMove):
        state.move(step, Step.RUNNING)

    plan = AssistantPlan(status=Plan.REJECTED)

    with pytest.raises(state.InvalidMove):
        state.move(plan, Plan.RUNNING)


def test_settled_status_is_honest():
    def steps(*statuses):
        return [PlanStep(status=status, included=True) for status in statuses]

    assert state.settled_status(steps(Step.SUCCEEDED)) == Plan.SUCCEEDED
    assert state.settled_status(steps(Step.SUCCEEDED, Step.FAILED)) == (
        Plan.PARTIALLY_SUCCEEDED
    )
    assert state.settled_status(steps(Step.FAILED)) == Plan.FAILED
    assert state.settled_status(steps(Step.CANCELLED)) == Plan.CANCELLED


def test_settled_plans_push_and_running_ones_do_not():
    view = {"id": "p", "title": "Cover Billing", "status": Plan.RUNNING, "steps": []}
    assert push_for(view) is None
    done = push_for({**view, "status": Plan.SUCCEEDED})
    assert done is not None and done.event == "assistant.plan.done"
    failed = push_for({**view, "status": Plan.FAILED})
    assert failed is not None and failed.event == "assistant.plan.failed"


# The graph ------------------------------------------------------------------------


def _calls_message(team: Team) -> AIMessage:
    return AIMessage(content="Billing is busy.", tool_calls=_calls(team))


async def _run_graph(team: Team, *replies, writes_allowed=True):
    model = ScriptedModel(responses=list(replies), calls=[])
    agent = make_agent(scripted_graph(model, router=route_to("action")))

    set_current_run(
        RunContext(
            principal=team.principal,
            thread_id=str(team.thread.id),
            writes_allowed=writes_allowed,
        )
    )

    return agent, model


async def test_the_graph_pauses_on_a_plan_and_approval_starts_it():
    team = await _team()
    agent, model = await _run_graph(team, _calls_message(team))
    thread = str(uuid.uuid4())

    try:
        first = await collect(
            agent.clone(), run_input("cover billing", thread_id=thread)
        )
        interrupts = [
            e for e in first if e.type == "CUSTOM" and e.name == "on_interrupt"
        ]
        assert interrupts
        plan = await AssistantPlan.objects.aget(thread=team.thread)
        assert await _messages(team) == 0

        resumed = await collect(
            agent.clone(),
            run_input(
                "",
                thread_id=thread,
                forwarded_props={
                    "command": {
                        "resume": {
                            "decision": "approve",
                            "plan_id": str(plan.id),
                            "revision": 1,
                        }
                    }
                },
            ),
        )
    finally:
        set_current_run(None)

    assert resumed[-1].type == "RUN_FINISHED"
    plan = await AssistantPlan.objects.aget(pk=plan.id)
    assert plan.status == Plan.RUNNING
    # The change is held, the model is asked for more, and its repeat of the
    # same change drafts the plan; the reply after approval is the graph's.
    assert len(model.calls) == 2


async def test_a_new_question_sets_the_waiting_plan_aside_and_is_answered():
    team = await _team()
    summary = AIMessage(content="This plan covers billing.")
    answer = AIMessage(content="PONG")
    agent, model = await _run_graph(team, _calls_message(team), summary, answer)
    thread = str(uuid.uuid4())

    try:
        await collect(agent.clone(), run_input("cover billing", thread_id=thread))
        plan = await AssistantPlan.objects.aget(thread=team.thread)
        second = await collect(agent.clone(), run_input("say PONG", thread_id=thread))
    finally:
        set_current_run(None)

    plan = await AssistantPlan.objects.aget(pk=plan.id)
    assert plan.status == Plan.REJECTED
    assert not [e for e in second if e.type == "CUSTOM" and e.name == "on_interrupt"]
    assert len(model.calls) == 3  # the new question reached the model
    assert model.calls[-1][-1].content.endswith("say PONG")
    assert await _messages(team) == 0


async def test_a_made_up_id_goes_back_to_the_model_and_no_plan_is_drafted():
    team = await _team()

    bad = AIMessage(
        content="",
        tool_calls=[
            {
                "id": "call_bad",
                "name": "notify_user",
                "args": {"agent_ids": ["agent_id_placeholder"], "message": "Hi"},
            }
        ],
    )

    sorry = AIMessage(content="I couldn't find that teammate. Who do you mean?")
    agent, model = await _run_graph(team, bad, sorry)

    try:
        await collect(agent.clone(), run_input("message them", thread_id="t-bad"))
    finally:
        set_current_run(None)

    assert not await AssistantPlan.objects.filter(thread=team.thread).aexists()
    assert len(model.calls) == 2  # the model saw the problem and answered again
    feedback = model.calls[1][-1]
    assert "placeholder" in str(feedback.content) or "Never invent" in str(
        feedback.content
    )


async def test_changes_proposed_one_after_another_make_one_plan():
    team = await _team()
    remind, notify = _calls(team)[1], _calls(team)[0]
    first = AIMessage(content="", tool_calls=[{**remind, "id": "call_one"}])
    second = AIMessage(content="", tool_calls=[{**notify, "id": "call_two"}])
    done = AIMessage(content="This plan **reminds you** and tells the team.")
    agent, model = await _run_graph(team, first, second, done)

    try:
        await collect(agent.clone(), run_input("do both", thread_id="t-held"))
    finally:
        set_current_run(None)

    plan = await AssistantPlan.objects.aget(thread=team.thread)
    steps = await _steps(plan)
    assert [step.tool_name for step in steps] == ["create_reminder", "notify_user"]
    assert "step 1" in str(model.calls[1][-1].content)
    assert plan.rationale == "This plan reminds you and tells the team."


async def test_lookups_and_changes_in_one_message_go_back_to_the_model():
    team = await _team()

    mixed = AIMessage(
        content="",
        tool_calls=[
            {"id": "call_look", "name": "list_queues", "args": {}},
            {
                "id": "call_change",
                "name": "create_reminder",
                "args": {
                    "text": "Review Billing",
                    "remind_at": (timezone.now() + timedelta(hours=2)).isoformat(),
                },
            },
        ],
    )

    later = AIMessage(content="Let me look that up first.")
    agent, model = await _run_graph(team, mixed, later)

    try:
        await collect(agent.clone(), run_input("remind me", thread_id="t-mixed"))
    finally:
        set_current_run(None)

    assert not await AssistantPlan.objects.filter(thread=team.thread).aexists()
    assert len(model.calls) == 2
    assert "lookups on their own first" in str(model.calls[1][-1].content)


def test_blocked_reasons_are_in_plain_words():
    from pydantic import BaseModel, ValidationError

    class Args(BaseModel):
        voice_agent_id: uuid.UUID
        name: str

    try:
        Args.model_validate({"voice_agent_id": "voice_agent_id_placeholder"})
    except ValidationError as error:
        reason = drafting.bad_args_reason(error)

    assert "voice agent" in reason
    assert "UUID" not in reason and "_id" not in reason


async def test_without_the_setting_write_tools_are_not_offered():
    team = await _team()
    agent, model = await _run_graph(
        team, AIMessage(content="I can't change that."), writes_allowed=False
    )

    try:
        await collect(agent.clone(), run_input("cover billing", thread_id="t-off"))
    finally:
        set_current_run(None)

    bound = {tool["function"]["name"] for tool in model.bound_tools}
    assert not bound & {"notify_user", "create_reminder"}

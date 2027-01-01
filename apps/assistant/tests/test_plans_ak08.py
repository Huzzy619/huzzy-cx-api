"""Action plans II (AK08): write tools, S11 approvals, step-up, undo, retry
and "until" changes.

Each tool previews from code, runs once per key and records what it did;
high-risk steps wait for someone else's approval; undo and retry are plans
the user approves like any other.
"""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.utils import timezone

from apps.actions.models import ActionRequest, HighRiskActionDefinition
from apps.actions.services import decisions as s11
from apps.agents.models import AgentQueueMembership
from apps.agents.presence import PresenceStatus, get_presence, set_presence
from apps.assistant.models import (
    AssistantEffect,
    AssistantPlan,
    AssistantSettings,
    AssistantThread,
    PlanStep,
)
from apps.assistant.plans import (
    approvals,
    decisions,
    drafting,
    execution,
    followups,
    reverts,
    step_up,
)
from apps.assistant.plans.events import load_view
from apps.assistant.tools import registry
from apps.assistant.tools.spec import Scope, ToolContext
from apps.campaigns.models import CallbackRequest, OutboundCampaign
from apps.common.exceptions import PermissionDeniedError
from apps.common.permissions import permissions_for_role
from apps.common.security import SecurityContext
from apps.contact_centres.models import Queue
from apps.identity.models import OrganisationMembership
from apps.interactions.models import InteractionAssignment
from apps.organisations.models import Organisation
from testkit import factories

pytestmark = [pytest.mark.integration, pytest.mark.django_db(transaction=True)]

Plan = AssistantPlan.Status
Step = PlanStep.Status
Role = OrganisationMembership.Role


def _principal(member) -> SecurityContext:
    return SecurityContext(
        user_id=str(member.user_id),
        organisation_id=str(member.organisation_id),
        membership_id=str(member.id),
        role=member.role,
        scopes=list(permissions_for_role(member.role)),
    )


class Floor:
    """A supervisor, Ngozi (an agent in Sales), and the Billing queue."""

    def __init__(self, member, org, ngozi, sales, billing, thread):
        self.member = member
        self.org = org
        self.ngozi = ngozi
        self.sales = sales
        self.billing = billing
        self.thread = thread

    @property
    def principal(self) -> SecurityContext:
        return _principal(self.member)


async def _floor(role=Role.SUPERVISOR) -> Floor:
    member = await factories.MembershipFactory.create(role=role)
    org = await Organisation.objects.aget(pk=member.organisation_id)
    ngozi = await factories.AgentProfileFactory.create(
        organisation=org,
        user=await factories.UserFactory.create(full_name="Ngozi Adebayo"),
    )
    sales = await factories.QueueFactory.create(organisation=org, name="Sales")
    billing = await factories.QueueFactory.create(
        organisation=org, contact_centre_id=sales.contact_centre_id, name="Billing"
    )
    await AgentQueueMembership.objects.acreate(
        organisation=org, agent=ngozi, queue=sales
    )
    thread = await AssistantThread.objects.acreate(
        organisation_id=member.organisation_id, user_id=member.user_id
    )
    # Changes are on for owners and admins by default; this floor turns them
    # on for supervisors and agents too.
    await AssistantSettings.objects.acreate(
        organisation=org, write_roles=["owner", "admin", "supervisor", "agent"]
    )

    return Floor(member, org, ngozi, sales, billing, thread)


async def _plan(floor: Floor, *calls: dict, principal=None) -> AssistantPlan:
    return await drafting.draft_plan(
        principal=principal or floor.principal,
        thread_id=floor.thread.id,
        timezone_name="Africa/Lagos",
        calls=[{"id": f"call_{i}", **call} for i, call in enumerate(calls)],
        rationale="Billing is busy.",
    )


async def _run(floor: Floor, plan: AssistantPlan, principal=None) -> AssistantPlan:
    await decisions.approve(plan.id, principal or floor.principal, plan.revision)
    await execution.execute_plan_inline(plan.id)
    return await AssistantPlan.objects.aget(pk=plan.id)


async def _steps(plan) -> list[PlanStep]:
    return [step async for step in PlanStep.objects.filter(plan=plan)]


def _move(floor: Floor, until=None) -> dict:
    args = {"agent_id": str(floor.ngozi.id), "queue_id": str(floor.billing.id)}

    if until is not None:
        args["until"] = until.isoformat()

    return {"name": "assign_agent_to_queue", "args": args}


async def _queues(floor: Floor) -> set[str]:
    names = AgentQueueMembership.objects.filter(agent=floor.ngozi).values_list(
        "queue__name", flat=True
    )
    return {name async for name in names}


# Queue moves, until-times and undo ----------------------------------------------------


async def test_move_until_3pm_previews_runs_and_reverts_by_itself():
    floor = await _floor()
    until = timezone.now() + timedelta(hours=2)
    plan = await _plan(floor, _move(floor, until))
    [step] = await _steps(plan)
    assert step.status == Step.DRAFT, step.blocked_reason
    assert step.description.startswith("Add Ngozi Adebayo to Billing until ")
    assert (step.preview["before"], step.preview["after"]) == (
        "Sales",
        "Billing, Sales",
    )
    assert await _queues(floor) == {"Sales"}  # nothing before approval

    plan = await _run(floor, plan)
    assert plan.status == Plan.SUCCEEDED
    assert await _queues(floor) == {"Sales", "Billing"}
    [step] = await _steps(plan)
    assert step.revert_at == until
    assert step.inverse == {
        "tool": "remove_agent_from_queue",
        "args": {"agent_id": str(floor.ngozi.id), "queue_id": str(floor.billing.id)},
    }

    assert await reverts.revert_due_steps() == 0  # not yet
    await PlanStep.objects.filter(pk=step.pk).aupdate(
        revert_at=timezone.now() - timedelta(seconds=1)
    )
    assert await reverts.revert_due_steps() == 1
    assert await _queues(floor) == {"Sales"}
    assert await reverts.revert_due_steps() == 0  # once only
    view = await load_view(plan.id)
    assert view["steps"][0]["reverted"] is True
    assert view["can_undo"] is False


async def test_undo_drafts_an_inverse_plan_that_runs_after_approval():
    floor = await _floor()
    await set_presence(
        organisation_id=floor.org.id,
        agent_id=floor.ngozi.id,
        status=PresenceStatus.AVAILABLE,
    )

    plan = await _run(
        floor,
        await _plan(
            floor,
            _move(floor),
            {
                "name": "set_agent_presence",
                "args": {"agent_id": str(floor.ngozi.id), "status": "away"},
            },
        ),
    )

    assert plan.status == Plan.SUCCEEDED
    view = await load_view(plan.id)
    assert view["can_undo"] is True

    undo = await followups.undo_plan(plan.id, floor.principal)
    assert undo["origin"] == "undo"
    assert undo["source_plan_id"] == str(plan.id)
    assert undo["status"] == Plan.AWAITING_USER
    # Last change first.
    assert [step["tool"] for step in undo["steps"]] == [
        "set_agent_presence",
        "remove_agent_from_queue",
    ]
    # Drafting again gives the same open undo plan.
    again = await followups.undo_plan(plan.id, floor.principal)
    assert again["id"] == undo["id"]

    await decisions.approve_follow_up(undo["id"], floor.principal, undo["revision"])
    await execution.execute_plan_inline(undo["id"])
    assert await _queues(floor) == {"Sales"}
    presence = await get_presence(organisation_id=floor.org.id, agent_id=floor.ngozi.id)
    assert presence == PresenceStatus.AVAILABLE
    source = await AssistantPlan.objects.aget(pk=plan.id)
    assert source.status == Plan.UNDONE


async def test_a_plan_from_the_conversation_is_not_approved_on_its_card():
    floor = await _floor()
    plan = await _plan(floor, _move(floor))

    with pytest.raises(decisions.PlanConflict):
        await decisions.approve_follow_up(plan.id, floor.principal, plan.revision)


async def test_retry_drafts_the_failed_steps_again():
    floor = await _floor()
    plan = await _plan(floor, _move(floor))
    await decisions.approve(plan.id, floor.principal, plan.revision)
    # The queue is gone by the time the step runs: the step fails.
    await PlanStep.objects.filter(plan=plan).aupdate(
        args={"agent_id": str(floor.ngozi.id), "queue_id": str(floor.ngozi.id)}
    )
    await execution.execute_plan_inline(plan.id)
    plan = await AssistantPlan.objects.aget(pk=plan.id)
    assert plan.status == Plan.FAILED
    view = await load_view(plan.id)
    assert view["can_retry"] is True

    retry = await followups.retry_plan(plan.id, floor.principal)
    assert retry["origin"] == "retry"
    assert [step["tool"] for step in retry["steps"]] == ["assign_agent_to_queue"]


# Queue settings, presence and campaigns -----------------------------------------------


async def test_queue_setting_change_is_validated_and_reversible():
    floor = await _floor(Role.ADMIN)
    bad = await _plan(
        floor,
        {
            "name": "update_queue_setting",
            "args": {
                "queue_id": str(floor.billing.id),
                "setting": "max_wait_seconds",
                "value": "9000",
            },
        },
    )

    [blocked] = await _steps(bad)
    assert blocked.status == Step.BLOCKED
    assert "5 to 3600" in blocked.blocked_reason

    floor.thread = await AssistantThread.objects.acreate(
        organisation_id=floor.member.organisation_id, user_id=floor.member.user_id
    )
    plan = await _run(
        floor,
        await _plan(
            floor,
            {
                "name": "update_queue_setting",
                "args": {
                    "queue_id": str(floor.billing.id),
                    "setting": "max_wait_seconds",
                    "value": "120",
                },
            },
        ),
    )

    assert plan.status == Plan.SUCCEEDED
    queue = await Queue.objects.aget(pk=floor.billing.id)
    assert queue.max_wait_seconds == 120
    [step] = await _steps(plan)
    assert step.inverse["args"]["value"] == "60"


async def test_pause_campaign_runs_once_and_resume_is_its_undo(monkeypatch):
    floor = await _floor(Role.ADMIN)
    campaign = await factories.OutboundCampaignFactory.create(
        organisation=floor.org, status=OutboundCampaign.Status.RUNNING
    )
    paused = []

    async def _pause(*, campaign, reason):
        paused.append(reason)
        campaign.status = OutboundCampaign.Status.PAUSED
        await campaign.asave(update_fields=["status"])

        return campaign

    monkeypatch.setattr(
        "apps.campaigns.services.dialling.facade.pause_campaign", _pause
    )
    plan = await _plan(
        floor,
        {"name": "pause_campaign", "args": {"campaign_id": str(campaign.id)}},
    )
    [step] = await _steps(plan)
    assert step.preview == {"before": "running", "after": "paused"}
    plan = await _run(floor, plan)
    assert plan.status == Plan.SUCCEEDED
    # Running the step again finds it done: no second pause.
    await execution.run_step(plan.id, 0)
    assert paused == ["Paused via Ask Kora"]
    [step] = await _steps(plan)
    assert step.inverse["tool"] == "resume_campaign"
    assert await AssistantEffect.objects.filter(
        idempotency_key=step.idempotency_key
    ).aexists()


# Conversations: agents act only on their own ------------------------------------------


async def test_an_agent_can_only_book_callbacks_for_their_own_live_conversation():
    floor = await _floor()
    agent_member = await OrganisationMembership.objects.aget(
        pk=floor.ngozi.membership_id
    )
    agent = _principal(agent_member)
    mine = await factories.InteractionFactory.create(
        organisation=floor.org, from_number="+2348012345678"
    )
    theirs = await factories.InteractionFactory.create(
        organisation=floor.org, from_number="+2348012345679"
    )

    await InteractionAssignment.objects.acreate(
        interaction=mine,
        agent=floor.ngozi,
        status=InteractionAssignment.Status.ACCEPTED,
    )

    spec = registry.get("create_callback")
    assert spec is not None and spec.scope_for(agent) == Scope.OWN

    agent_thread = await AssistantThread.objects.acreate(
        organisation_id=floor.org.id, user_id=agent_member.user_id
    )
    plan = await drafting.draft_plan(
        principal=agent,
        thread_id=agent_thread.id,
        timezone_name="Africa/Lagos",
        calls=[
            {
                "id": "mine",
                "name": "create_callback",
                "args": {"interaction_id": str(mine.id), "reason": "Refund"},
            },
            {
                "id": "theirs",
                "name": "create_callback",
                "args": {"interaction_id": str(theirs.id)},
            },
        ],
    )

    first, second = await _steps(plan)
    assert first.status == Step.DRAFT
    assert second.status == Step.BLOCKED
    assert second.blocked_reason == "You can't act on that conversation."

    await decisions.edit_step(
        plan.id, agent, index=1, revision=plan.revision, included=False
    )
    await decisions.approve(plan.id, agent, plan.revision + 1)
    await execution.execute_plan_inline(plan.id)
    first, _ = await _steps(plan)
    assert first.status == Step.SUCCEEDED, first.error_text
    callback = await CallbackRequest.objects.aget(pk=first.result["callback_id"])
    assert callback.interaction_id == mine.id
    assert callback.callback_reason == "Refund"
    assert first.inverse["tool"] == "cancel_callback"


async def test_set_disposition_records_the_old_code_for_undo():
    floor = await _floor()
    interaction = await factories.InteractionFactory.create(
        organisation=floor.org, disposition_code="no_answer"
    )
    plan = await _run(
        floor,
        await _plan(
            floor,
            {
                "name": "set_disposition",
                "args": {"interaction_id": str(interaction.id), "code": "resolved"},
            },
        ),
    )

    assert plan.status == Plan.SUCCEEDED
    await interaction.arefresh_from_db()
    assert interaction.disposition_code == "resolved"
    [step] = await _steps(plan)
    assert step.inverse == {
        "tool": "set_disposition",
        "args": {"interaction_id": str(interaction.id), "code": "no_answer"},
    }


# High-risk steps: S11 approval, four-eyes, step-up ------------------------------------


async def _high_risk(floor: Floor, tool="assign_agent_to_queue", hours=24):
    return await HighRiskActionDefinition.objects.acreate(
        organisation=floor.org,
        code=approvals.definition_code(tool),
        tiers=[{"max_amount": None, "roles": ["admin"]}],
        maximum_amount=Decimal("0"),
        requires_verified_customer=False,
        approval_sla_hours=hours,
    )


async def _approver(floor: Floor):
    member = await factories.MembershipFactory.create(
        organisation=floor.org, role=Role.ADMIN
    )
    return member


async def _approved_with_step_up(floor: Floor, plan: AssistantPlan) -> None:
    from apps.actions.utils import DecisionClient

    with pytest.raises(step_up.StepUpRequired):
        await decisions.approve(plan.id, floor.principal, plan.revision)

    user = await floor.member.user.__class__.objects.aget(pk=floor.member.user_id)
    user.set_password("correct horse")
    await user.asave()

    client = DecisionClient(
        is_mobile=False,
        step_up_token=None,
        user_id=str(floor.member.user_id),
        organisation_id=str(floor.org.id),
        device_session_id=None,
    )

    with pytest.raises(PermissionDeniedError):
        await step_up.confirm(plan.id, client, password="wrong")

    assert await step_up.confirm(plan.id, client, password="correct horse") == (
        "password"
    )
    await decisions.approve(plan.id, floor.principal, plan.revision)


async def test_a_high_risk_step_waits_for_someone_elses_approval():
    floor = await _floor()
    await _high_risk(floor)
    plan = await _plan(floor, _move(floor))
    assert plan.needs_step_up is True
    [step] = await _steps(plan)
    assert step.risk == PlanStep.Risk.HIGH

    await _approved_with_step_up(floor, plan)
    await execution.execute_plan_inline(plan.id)
    [step] = await _steps(plan)
    assert step.status == Step.AWAITING_APPROVAL
    assert await _queues(floor) == {"Sales"}
    view = await load_view(plan.id)
    assert view["steps"][0]["waiting_for"] == ["admin"]
    request = await ActionRequest.objects.aget(plan_step=step)
    assert request.origin == ActionRequest.Origin.ASK_KORA
    assert request.interaction_id is None
    assert request.payload["description"] == step.description

    # The plan's creator can't approve their own step (four-eyes).
    with pytest.raises(PermissionDeniedError):
        await s11.approve_action(
            request_id=request.id,
            organisation_id=floor.org.id,
            user_id=floor.member.user_id,
        )

    approver = await _approver(floor)
    await s11.approve_action(
        request_id=request.id, organisation_id=floor.org.id, user_id=approver.user_id
    )
    # Inline executor: the decision runs the plan on.
    plan = await AssistantPlan.objects.aget(pk=plan.id)
    assert plan.status == Plan.SUCCEEDED
    assert await _queues(floor) == {"Sales", "Billing"}
    await request.arefresh_from_db()
    assert request.status == ActionRequest.Status.SUCCEEDED


async def test_a_rejected_step_fails_and_steps_that_need_it_are_skipped():
    floor = await _floor()
    await _high_risk(floor)
    plan = await _plan(floor, _move(floor))
    await PlanStep.objects.filter(plan=plan).aupdate(depends_on=[])
    await _approved_with_step_up(floor, plan)
    await execution.execute_plan_inline(plan.id)
    request = await ActionRequest.objects.aget(plan_step__plan=plan)
    approver = await _approver(floor)
    await s11.reject_action(
        request_id=request.id, organisation_id=floor.org.id, user_id=approver.user_id
    )
    plan = await AssistantPlan.objects.aget(pk=plan.id)
    assert plan.status == Plan.FAILED
    [step] = await _steps(plan)
    assert step.error_code == approvals.APPROVAL_REJECTED
    assert await _queues(floor) == {"Sales"}


async def test_an_approval_nobody_gives_in_time_fails_the_step():
    floor = await _floor()
    await _high_risk(floor, hours=1)
    plan = await _plan(floor, _move(floor))
    await _approved_with_step_up(floor, plan)
    await execution.execute_plan_inline(plan.id)
    await ActionRequest.objects.filter(plan_step__plan=plan).aupdate(
        created_at=timezone.now() - timedelta(hours=2)
    )
    await execution.execute_plan_inline(plan.id)
    [step] = await _steps(plan)
    assert step.status == Step.FAILED
    assert step.error_code == approvals.APPROVAL_EXPIRED
    request = await ActionRequest.objects.aget(plan_step=step)
    assert request.status == ActionRequest.Status.REJECTED


async def test_stopping_a_plan_closes_its_waiting_approvals():
    floor = await _floor()
    await _high_risk(floor)
    plan = await _plan(floor, _move(floor))
    await _approved_with_step_up(floor, plan)
    await execution.execute_plan_inline(plan.id)
    await decisions.cancel(plan.id, floor.principal)
    plan = await AssistantPlan.objects.aget(pk=plan.id)
    assert plan.status == Plan.CANCELLED
    request = await ActionRequest.objects.aget(plan_step__plan=plan)
    assert request.status == ActionRequest.Status.REJECTED


# Reconcile ----------------------------------------------------------------------------


async def test_a_timeout_is_reconciled_from_the_effect_not_retried(monkeypatch):
    """The change went through but the call raised: the step checks what
    happened and succeeds, without making the change again."""

    floor = await _floor()
    plan = await _plan(floor, _move(floor))
    await decisions.approve(plan.id, floor.principal, plan.revision)

    from apps.assistant.tools.domains import routing_write

    original = routing_write.assign_execute
    runs = []

    async def _times_out(ctx: ToolContext, args, key):
        runs.append(key)
        await original(ctx, args, key)
        raise TimeoutError("the routing service didn't answer")

    from dataclasses import replace

    spec = registry.get("assign_agent_to_queue")
    assert spec is not None and spec.write is not None
    patched = replace(spec, write=replace(spec.write, execute=_times_out))
    real_get = registry.get
    monkeypatch.setattr(
        registry,
        "get",
        lambda name: patched if name == "assign_agent_to_queue" else real_get(name),
    )

    await execution.execute_plan_inline(plan.id)
    [step] = await _steps(plan)
    assert step.status == Step.SUCCEEDED
    assert len(runs) == 1
    assert await _queues(floor) == {"Sales", "Billing"}


# Write-tool contract ------------------------------------------------------------------


AK08_TOOLS = {
    "transfer_interaction",
    "set_disposition",
    "create_callback",
    "cancel_callback",
    "assign_agent_to_queue",
    "remove_agent_from_queue",
    "update_queue_setting",
    "set_agent_presence",
    "pause_campaign",
    "resume_campaign",
}


def test_every_ak08_tool_has_dry_run_execute_and_observe():
    for name in AK08_TOOLS:
        spec = registry.get(name)
        assert spec is not None, name
        assert spec.write is not None, name
        assert spec.write.dry_run and spec.write.execute and spec.write.observe


def test_an_agent_is_offered_only_the_conversation_tools_for_their_own_work():
    agent = SecurityContext(
        user_id="u",
        organisation_id="o",
        membership_id="m",
        role="agent",
        scopes=list(permissions_for_role("agent")),
    )

    offered = {
        name
        for name in AK08_TOOLS
        if (spec := registry.get(name)) and spec.scope_for(agent) is not None
    }

    assert offered <= {
        "transfer_interaction",
        "set_disposition",
        "create_callback",
        "cancel_callback",
    }

    for name in offered:
        spec = registry.get(name)
        assert spec is not None and spec.scope_for(agent) == Scope.OWN

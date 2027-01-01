"""Plans for the "My plans" list and the plan card's REST calls (AK07).

Approval and rejection arrive as answers to the thread's interrupt
(``graph.py``); editing, refreshing and stopping are plain requests, because
they don't end the conversation's pause.
"""

from typing import Any

from apps.actions.utils import DecisionClient
from apps.assistant.models import AssistantPlan, PlanStep
from apps.assistant.plans import (
    approvals,
    decisions,
    events,
    followups,
    spoken,
    step_up,
)
from apps.assistant.plans.events import plan_view
from apps.assistant.services.changes.writes import writes_allowed
from apps.common.base_service import BaseService
from apps.common.exceptions import NotFoundError, PermissionDeniedError
from apps.common.security import SecurityContext
from apps.organisations.repositories.organisation import organisation_repository

PAGE_SIZE = 50


async def _timezone(principal: SecurityContext) -> str:
    organisation = await organisation_repository.aget(id=principal.organisation_id)
    return organisation.timezone or "UTC"


class ListPlansService(BaseService):
    def __init__(
        self,
        *,
        principal: SecurityContext,
        status: str | None = None,
        thread_id=None,
    ):
        self.principal = principal
        self.status = status
        self.thread_id = thread_id

    async def process(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        plans = AssistantPlan.objects.filter(
            organisation_id=self.principal.organisation_id,
            created_by_id=self.principal.user_id,
        ).order_by("-created_at")

        if self.status:
            plans = plans.filter(status=self.status)
        if self.thread_id:
            plans = plans.filter(thread_id=self.thread_id)

        rows = [plan async for plan in plans[:PAGE_SIZE]]
        steps: dict[Any, list[PlanStep]] = {plan.id: [] for plan in rows}
        async for step in PlanStep.objects.filter(plan_id__in=list(steps)):
            steps[step.plan_id].append(step)

        return {
            "items": [plan_view(plan, steps[plan.id]) for plan in rows],
            "count": await plans.acount(),
        }


class GetPlanService(BaseService):
    def __init__(self, *, principal: SecurityContext, plan_id):
        self.principal = principal
        self.plan_id = plan_id

    async def process(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        plan = await AssistantPlan.objects.filter(
            pk=self.plan_id,
            organisation_id=self.principal.organisation_id,
            created_by_id=self.principal.user_id,
        ).afirst()
        if plan is None:
            raise NotFoundError("Plan not found.")

        steps = [step async for step in PlanStep.objects.filter(plan=plan)]
        return plan_view(plan, steps)


class EditPlanStepService(BaseService):
    def __init__(
        self,
        *,
        principal: SecurityContext,
        plan_id,
        index: int,
        revision: int,
        included: bool | None,
        changes: dict[str, Any] | None,
    ):
        self.principal = principal
        self.plan_id = plan_id
        self.index = index
        self.revision = revision
        self.included = included
        self.changes = changes

    async def process(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return await decisions.edit_step(
            self.plan_id,
            self.principal,
            index=self.index,
            revision=self.revision,
            changes=self.changes,
            included=self.included,
            timezone_name=await _timezone(self.principal),
        )


class RefreshPlanService(BaseService):
    def __init__(self, *, principal: SecurityContext, plan_id, revision: int):
        self.principal = principal
        self.plan_id = plan_id
        self.revision = revision

    async def process(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return await decisions.refresh(
            self.plan_id,
            self.principal,
            revision=self.revision,
            timezone_name=await _timezone(self.principal),
        )


class CancelPlanService(BaseService):
    def __init__(self, *, principal: SecurityContext, plan_id):
        self.principal = principal
        self.plan_id = plan_id

    async def process(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return await decisions.cancel(self.plan_id, self.principal)


class ApprovePlanService(BaseService):
    """Approve an undo or retry plan on its card (AK08)."""

    def __init__(self, *, principal: SecurityContext, plan_id, revision: int):
        self.principal = principal
        self.plan_id = plan_id
        self.revision = revision

    async def process(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return await decisions.approve_follow_up(
            self.plan_id, self.principal, self.revision
        )


class UndoPlanService(BaseService):
    def __init__(self, *, principal: SecurityContext, plan_id):
        self.principal = principal
        self.plan_id = plan_id

    async def process(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return await followups.undo_plan(
            self.plan_id,
            self.principal,
            timezone_name=await _timezone(self.principal),
        )


class RetryPlanService(BaseService):
    def __init__(self, *, principal: SecurityContext, plan_id):
        self.principal = principal
        self.plan_id = plan_id

    async def process(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return await followups.retry_plan(
            self.plan_id,
            self.principal,
            timezone_name=await _timezone(self.principal),
        )


class PlanStepUpService(BaseService):
    """The user confirms it's them before approving a high-risk plan."""

    def __init__(self, *, client: DecisionClient, plan_id, password: str):
        self.client = client
        self.plan_id = plan_id
        self.password = password

    async def process(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        exists = await AssistantPlan.objects.filter(
            pk=self.plan_id,
            organisation_id=self.client.organisation_id,
            created_by_id=self.client.user_id,
        ).aexists()
        if not exists:
            raise NotFoundError("Plan not found.")

        method = await step_up.confirm(
            self.plan_id, self.client, password=self.password
        )
        return {"method": method, "expires_in": step_up.PROOF_SECONDS}


class SpokenDecisionService(BaseService):
    """Read what the user said after a plan was read aloud (AK17).

    Saying yes is remembered for the revision the user heard, and only when
    every step is low risk. The caller then resumes the conversation as a tap
    does, so approval, step-up and the workflow are one path (ASK-VOICE-43).
    """

    def __init__(
        self,
        *,
        principal: SecurityContext,
        plan_id,
        utterance: str,
        revision: int,
        judge: spoken.Judge | None = None,
        frame_attached: bool = False,
    ):
        self.principal = principal
        self.plan_id = plan_id
        self.utterance = utterance
        self.revision = revision
        self.judge = judge
        self.frame_attached = frame_attached

    async def process(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        """Decide whether a spoken "yes" is enough to approve this plan.

        It never runs the plan. It marks this exact revision as approved by voice, so a
        plan that changed afterwards needs a new yes. A tap is still needed for risky
        steps and while a screen is being shared.
        """

        plan = await AssistantPlan.objects.filter(
            pk=self.plan_id,
            organisation_id=self.principal.organisation_id,
            created_by_id=self.principal.user_id,
        ).afirst()
        if plan is None:
            raise NotFoundError("Plan not found.")
        # Same checks as a tap: waiting, not expired, the revision that was read.
        if plan.status != AssistantPlan.Status.AWAITING_USER:
            raise decisions.PlanConflict("This plan has already been decided.")
        if events.is_expired(plan):
            raise decisions.PlanExpired("This plan expired.")
        if plan.revision != self.revision:
            raise decisions.StaleRevision("This plan changed since it was read out.")

        decision = await spoken.classify(self.utterance, plan.title, self.judge)
        if decision != "approve":
            return {"decision": decision, "spoken_allowed": False, "reason": ""}

        if self.frame_attached:
            # What is on a shared screen or camera can say anything, and so can a
            # voice in the room: while sharing, an approval is a tap (ASK-VOICE-44).
            return {
                "decision": "approve",
                "spoken_allowed": False,
                "reason": spoken.SHARING_REASON,
            }

        if not await writes_allowed(self.principal):
            raise PermissionDeniedError("Ask Kora can't make changes for you here.")

        steps = [step async for step in PlanStep.objects.filter(plan=plan)]
        reason = spoken.needs_tap_reason(
            plan, steps, await approvals.high_risk_tools(plan.organisation_id)
        )
        if reason:
            return {"decision": "approve", "spoken_allowed": False, "reason": reason}

        plan.spoken_ok_revision = plan.revision
        await plan.asave(update_fields=["spoken_ok_revision", "updated_at"])

        return {"decision": "approve", "spoken_allowed": True, "reason": ""}

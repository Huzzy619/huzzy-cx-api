"""High-risk plan steps wait for someone else's approval (ASK-PLAN-23).

An organisation marks an Ask Kora tool as high-risk by adding an S11
definition whose code is ``ask_kora.<tool name>``. A step of that tool then:

1. creates an S11 ``ActionRequest`` (origin Ask Kora, linked to the step) and
   tells the approvers, in one transaction;
2. waits in ``awaiting_approval`` while approvers decide in the usual
   approvals screens (web and phone). The plan's creator can't approve their
   own step (four-eyes);
3. runs when the request is approved, fails when it is rejected, and fails
   when nobody decides within the definition's time limit.

No S11 workflow runs for these requests: the plan's own workflow checks the
request each time it looks at the step.
"""

from decimal import Decimal

from django.utils import timezone

from apps.actions.models import ActionRequest, HighRiskActionDefinition
from apps.actions.services.policy import snapshot_for
from apps.actions.utils import expires_at
from apps.assistant.models import AssistantPlan, PlanStep
from apps.common.db import atomic_core
from apps.common.outbox import write_outbox_event
from apps.organisations.models import Organisation

PENDING_EVENT = "high_risk_action.pending_approval"
APPROVAL_REJECTED = "approval_rejected"
APPROVAL_EXPIRED = "approval_expired"


def definition_code(tool_name: str) -> str:
    return f"ask_kora.{tool_name}"


async def high_risk_tools(organisation_id) -> set[str]:
    """Tool names this organisation sends for approval."""

    codes = HighRiskActionDefinition.objects.filter(
        organisation_id=organisation_id,
        code__startswith="ask_kora.",
        is_active=True,
    ).values_list("code", flat=True)
    return {code.removeprefix("ask_kora.") async for code in codes}


@atomic_core
def request_approval(plan: AssistantPlan, step: PlanStep) -> ActionRequest | None:
    """Open the step's approval request. None when the organisation no longer
    sends this tool for approval (the step then just runs)."""

    existing = ActionRequest.objects.filter(plan_step=step).first()
    if existing is not None:
        return existing

    definition = HighRiskActionDefinition.objects.filter(
        organisation_id=plan.organisation_id,
        code=definition_code(step.tool_name),
        is_active=True,
    ).first()
    if definition is None:
        definition = _default_definition(plan.organisation_id, step.tool_name)
    if definition is None:
        return None

    amount = Decimal("0")
    request = ActionRequest.objects.create(
        organisation_id=plan.organisation_id,
        interaction=None,
        definition=definition,
        amount=amount,
        currency=definition.currency,
        payload={
            "description": step.description,
            "before": step.preview.get("before", ""),
            "after": step.preview.get("after", ""),
            "rationale": plan.rationale,
            "plan_id": str(plan.id),
        },
        initiator_user_id=plan.created_by_id,
        initiated_by=ActionRequest.Initiator.USER,
        status=ActionRequest.Status.PENDING_APPROVAL,
        policy_snapshot=snapshot_for(definition, amount),
        correlation_id=plan.id,
        origin=ActionRequest.Origin.ASK_KORA,
        plan_step=step,
    )

    write_outbox_event(
        organisation=Organisation(pk=plan.organisation_id),
        aggregate_type="action_request",
        aggregate_id=request.id,
        event_type=PENDING_EVENT,
        payload={
            "request_id": str(request.id),
            "amount": "0",
            "roles": list(request.policy_snapshot.get("roles") or []),
            "origin": ActionRequest.Origin.ASK_KORA,
        },
        correlation_id=plan.id,
    )

    return request


def _default_definition(
    organisation_id, tool_name: str
) -> HighRiskActionDefinition | None:
    """The approval rule for a tool that always needs approval (its write
    contract names ``approval_roles``), made the first time it is needed.
    An organisation can't turn it off by deactivating it: it is made again
    only when missing, and a deactivated one still counts."""

    from apps.assistant.tools import registry

    spec = registry.get(tool_name)
    roles = list(spec.write.approval_roles) if spec and spec.write else []
    if not roles:
        return None

    definition, _created = HighRiskActionDefinition.objects.get_or_create(
        organisation_id=organisation_id,
        code=definition_code(tool_name),
        defaults={
            "tiers": [{"max_amount": None, "roles": roles}],
            "maximum_amount": Decimal("0"),
            "requires_verified_customer": False,
            "approval_sla_hours": 24,
        },
    )

    return definition


async def approval_for(step: PlanStep) -> ActionRequest | None:
    return await (
        ActionRequest.objects.select_related("definition")
        .filter(plan_step=step)
        .order_by("-created_at")
        .afirst()
    )


async def verdict(request: ActionRequest) -> str:
    """approved, rejected, expired or waiting. An expired request is closed
    as rejected so approvers stop seeing it."""

    if request.status in {
        ActionRequest.Status.APPROVED,
        ActionRequest.Status.SUCCEEDED,
    }:
        return "approved"

    if request.status == ActionRequest.Status.REJECTED:
        return "rejected"

    deadline = expires_at(request)
    if deadline is not None and timezone.now() >= deadline:
        await ActionRequest.objects.filter(
            pk=request.id, status=ActionRequest.Status.PENDING_APPROVAL
        ).aupdate(status=ActionRequest.Status.REJECTED)
        return "expired"

    return "waiting"


async def mark_done(request: ActionRequest, ok: bool) -> None:
    """The approved step ran: close the request with its outcome."""

    status = ActionRequest.Status.SUCCEEDED if ok else ActionRequest.Status.FAILED
    await ActionRequest.objects.filter(pk=request.id).aupdate(status=status)


async def approver_roles(step: PlanStep) -> list[str]:
    """Who the step is waiting for, for "Waiting for approval from …"."""

    request = await approval_for(step)
    if request is None:
        return []

    return list((request.policy_snapshot or {}).get("roles") or [])

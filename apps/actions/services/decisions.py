"""Separation of duties runs here, before any Temporal signal."""

import logging
from dataclasses import dataclass

from django.conf import settings
from django.db import IntegrityError
from django.utils import timezone

from apps.actions.models import ActionRequest, ApprovalDecision
from apps.actions.services.ledger import execute_action, load_request
from apps.common.db import atomic_core
from apps.common.exceptions import (
    PermissionDeniedError,
    ServiceUnavailableError,
    ValidationError,
)
from apps.identity.models import OrganisationMembership

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class DecisionAudit:
    """Where and how a decision was made (M10). The web passes the default."""

    channel: str = ApprovalDecision.Channel.WEB
    step_up_method: str = ""
    device_session_id: str | None = None
    reason: str = ""


WEB = DecisionAudit()


async def approve_action(
    *, request_id, organisation_id, user_id, audit: DecisionAudit = WEB
) -> dict:
    return await _decide(
        request_id=request_id,
        organisation_id=organisation_id,
        user_id=user_id,
        decision=ApprovalDecision.Decision.APPROVED,
        audit=audit,
    )


async def reject_action(
    *, request_id, organisation_id, user_id, audit: DecisionAudit = WEB
) -> dict:
    return await _decide(
        request_id=request_id,
        organisation_id=organisation_id,
        user_id=user_id,
        decision=ApprovalDecision.Decision.REJECTED,
        audit=audit,
    )


async def _decide(
    *, request_id, organisation_id, user_id, decision: str, audit: DecisionAudit
) -> dict:
    request = await load_request(request_id=request_id, organisation_id=organisation_id)
    if request.status != ActionRequest.Status.PENDING_APPROVAL:
        raise ValidationError("This action is not waiting for a decision.")

    _refuse_initiator(request, user_id)

    membership = await OrganisationMembership.objects.filter(
        organisation_id=organisation_id,
        user_id=user_id,
        status=OrganisationMembership.Status.ACTIVE,
    ).afirst()
    if membership is None:
        raise PermissionDeniedError("Approver is not a member of this organisation.")

    try:
        status, quorum = await _record_decision(
            request_id=request.id,
            user_id=user_id,
            role=membership.role,
            decision=decision,
            audit=audit,
        )
    except IntegrityError as exc:
        raise ValidationError("This user has already decided.") from exc

    await _after(
        request,
        decision=decision,
        quorum=quorum,
        user_id=user_id,
        role=membership.role,
    )

    if quorum and _hra_mode() == "celery":
        await request.arefresh_from_db(fields=["status"])
        status = request.status

    await _tell_approvers(request, user_id=user_id)
    return {"id": str(request.id), "status": status}


async def _tell_approvers(request: ActionRequest, *, user_id) -> None:
    """Other approvers see the decision live; never fails the decision."""

    from apps.actions.live import notify_decided

    try:
        await notify_decided(
            request_id=request.id,
            organisation_id=request.organisation_id,
            decided_by=user_id,
        )
    except Exception:  # noqa: BLE001
        logger.warning("approval decided notice failed request=%s", request.id)


@atomic_core
def _record_decision(
    *, request_id, user_id, role: str, decision: str, audit: DecisionAudit
):
    """Record one approver's decision and say whether the action now has every approval.

    The request row is locked, so two people deciding at once are handled one after
    the other. Each required role approves once, and one person decides at most
    once even when they hold several roles. A single rejection settles the request.
    """

    request = ActionRequest.objects.select_for_update().get(pk=request_id)
    if request.status != ActionRequest.Status.PENDING_APPROVAL:
        raise ValidationError("This action is not waiting for a decision.")

    required = list((request.policy_snapshot or {}).get("roles") or [])

    granted = set(
        request.decisions.filter(
            decision=ApprovalDecision.Decision.APPROVED
        ).values_list("role", flat=True)
    )

    if decision == ApprovalDecision.Decision.APPROVED:
        if role not in required or role in granted:
            raise PermissionDeniedError("This role is not required for the action.")
    elif role not in required:
        raise PermissionDeniedError("This role cannot decide the action.")

    if request.decisions.filter(approver_id=user_id).exists():
        raise ValidationError("This user has already decided.")

    ApprovalDecision.objects.create(
        request=request,
        approver_id=user_id,
        role=role,
        decision=decision,
        decided_at=timezone.now(),
        reason=audit.reason,
        channel=audit.channel,
        step_up_method=audit.step_up_method,
        device_session_id=audit.device_session_id,
    )

    if decision == ApprovalDecision.Decision.REJECTED:
        request.status = ActionRequest.Status.REJECTED
        request.save(update_fields=["status", "updated_at"])

        from apps.actions.services.events import emit_terminal

        emit_terminal(request)

    quorum = set(required).issubset(granted | {role})
    return request.status, quorum


def _refuse_initiator(request: ActionRequest, user_id) -> None:
    if request.initiator_user_id and str(request.initiator_user_id) == str(user_id):
        logger.error(
            "sod violation organisation=%s request=%s user=%s",
            request.organisation_id,
            request.id,
            user_id,
        )
        raise PermissionDeniedError("The initiator cannot decide this action.")


def _hra_mode() -> str:
    return str(getattr(settings, "TEMPORAL_HRA", "temporal") or "temporal")


async def _after(request, *, decision: str, quorum: bool, user_id, role: str) -> None:
    """Tell whatever is waiting on this action about the decision.

    Ask Kora actions go back to their plan. In Celery mode the action runs here
    once every approval is in. Otherwise the action's Temporal workflow is
    signalled, and then the canvas run that asked for it, but only once the request
    is settled: a canvas run waits for the outcome, not for each vote.

    A missing action workflow is recovered by ``_workflow_missing``. A missing
    canvas run has simply finished, so that is only logged.
    """

    if request.origin == ActionRequest.Origin.ASK_KORA:
        await _after_plan_step(request, decision=decision, quorum=quorum)
        return

    if _hra_mode() == "celery":
        if decision == ApprovalDecision.Decision.REJECTED:
            return

        if quorum:
            await execute_action(
                request_id=request.id,
                organisation_id=request.organisation_id,
            )

        return

    from apps.interactions.services import temporal_bridge

    name = (
        "approval.rejected"
        if decision == ApprovalDecision.Decision.REJECTED
        else "approval.granted"
    )

    payload = {
        "approver_user_id": str(user_id),
        "role": role,
        "decision": decision,
    }

    from temporalio.service import RPCError, RPCStatusCode

    # The decision is already saved by now, so a failure to notify the workflow
    # must never be reported as "the decision failed". Degrade explicitly instead
    # of leaking a 500 traceback.
    try:
        await temporal_bridge.signal_workflow(
            workflow_id=f"hra:{request.id}",
            name=name,
            organisation_id=request.organisation_id,
            payload=payload,
        )
    except RPCError as exc:
        if exc.status == RPCStatusCode.NOT_FOUND:
            await _workflow_missing(request, decision=decision, quorum=quorum)
        else:
            logger.exception("approval signal failed request=%s", request.id)
            raise _workflow_unreachable() from exc
    except (
        OSError,
        TimeoutError,
        RuntimeError,
    ) as exc:  # Temporal raises RuntimeError on connect failure
        logger.exception("approval workflow unreachable request=%s", request.id)
        raise _workflow_unreachable() from exc

    # A canvas run goes on only when everyone needed has said yes.
    settled = quorum or decision == ApprovalDecision.Decision.REJECTED
    if not (settled and request.workflow_run_id and _workflows_temporal()):
        return

    try:
        await temporal_bridge.signal_workflow(
            workflow_id=f"dagrun:{request.workflow_run_id}",
            name=name,
            organisation_id=request.organisation_id,
            payload=payload,
        )
    except RPCError as exc:
        if exc.status == RPCStatusCode.NOT_FOUND:
            logger.warning("canvas run already over request=%s", request.id)
            return

        logger.exception("approval signal failed request=%s", request.id)
        raise _workflow_unreachable() from exc
    except (
        OSError,
        TimeoutError,
        RuntimeError,
    ) as exc:  # Temporal raises RuntimeError on connect failure
        logger.exception("approval workflow unreachable request=%s", request.id)
        raise _workflow_unreachable() from exc


async def _after_plan_step(request, *, decision: str, quorum: bool) -> None:
    """An Ask Kora plan step: the plan runs the step itself (AK08)."""

    from apps.assistant.plans.starter import nudge_plan

    if decision == ApprovalDecision.Decision.APPROVED:
        if not quorum:
            return
        await ActionRequest.objects.filter(
            pk=request.id, status=ActionRequest.Status.PENDING_APPROVAL
        ).aupdate(status=ActionRequest.Status.APPROVED)

    plan_id = (
        await ActionRequest.objects.filter(pk=request.id)
        .values_list("plan_step__plan_id", flat=True)
        .afirst()
    )
    if plan_id is not None:
        await nudge_plan(plan_id=plan_id, organisation_id=request.organisation_id)


def _workflow_unreachable() -> ServiceUnavailableError:
    return ServiceUnavailableError(
        "Your decision was saved, but the approval workflow could not be notified. "
        "Try again in a moment or contact support."
    )


async def _workflow_missing(request, *, decision: str, quorum: bool) -> None:
    """No workflow exists for this request (never started, or already finished).

    A rejection is already terminal in the database, so there is nothing more to do.
    An approval that completed quorum runs in-process, the same path as
    ``TEMPORAL_HRA=celery``.
    """

    logger.warning(
        "no approval workflow for request=%s decision=%s", request.id, decision
    )
    if decision == ApprovalDecision.Decision.APPROVED and quorum:
        await execute_action(
            request_id=request.id, organisation_id=request.organisation_id
        )


def _workflows_temporal() -> bool:
    mode = str(getattr(settings, "TEMPORAL_WORKFLOWS", "temporal") or "temporal")
    return mode == "temporal"

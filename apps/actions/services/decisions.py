"""Separation of duties runs here, before any Temporal signal."""

import logging

from django.conf import settings
from django.db import IntegrityError
from django.utils import timezone

from apps.actions.models import ActionRequest, ApprovalDecision
from apps.actions.services.ledger import execute_action, load_request
from apps.common.db import atomic_core
from apps.common.exceptions import PermissionDeniedError, ValidationError
from apps.identity.models import OrganisationMembership

logger = logging.getLogger(__name__)


async def approve_action(*, request_id, organisation_id, user_id) -> dict:
    return await _decide(
        request_id=request_id,
        organisation_id=organisation_id,
        user_id=user_id,
        decision=ApprovalDecision.Decision.APPROVED,
    )


async def reject_action(*, request_id, organisation_id, user_id) -> dict:
    return await _decide(
        request_id=request_id,
        organisation_id=organisation_id,
        user_id=user_id,
        decision=ApprovalDecision.Decision.REJECTED,
    )


async def _decide(*, request_id, organisation_id, user_id, decision: str) -> dict:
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
    return {"id": str(request.id), "status": status}


@atomic_core
def _record_decision(*, request_id, user_id, role: str, decision: str):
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
    await temporal_bridge.signal_workflow(
        workflow_id=f"hra:{request.id}",
        name=name,
        organisation_id=request.organisation_id,
        payload=payload,
    )
    if request.workflow_run_id and _workflows_temporal():
        await temporal_bridge.signal_workflow(
            workflow_id=f"dagrun:{request.workflow_run_id}",
            name=name,
            organisation_id=request.organisation_id,
            payload=payload,
        )


def _workflows_temporal() -> bool:
    mode = str(getattr(settings, "TEMPORAL_WORKFLOWS", "temporal") or "temporal")
    return mode == "temporal"

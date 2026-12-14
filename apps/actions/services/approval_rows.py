"""The typed approval rows (summary and detail) the desk and live feed show."""

from __future__ import annotations

from apps.actions.models import ActionRequest, ApprovalDecision
from apps.actions.repositories import approval_decision_repository
from apps.actions.utils import Viewer, awaiting, expires_at, required_roles
from apps.identity.repositories import user_repository
from apps.interactions.repositories.interaction import interaction_summary_repository


async def _names(user_ids) -> dict[str, str]:
    ids = {uid for uid in user_ids if uid}
    if not ids:
        return {}
    return await user_repository.afull_names_by_ids(ids)


async def action_summary(row: ActionRequest, viewer: Viewer) -> dict:
    decided_by = await approval_decision_repository.approver_ids_for(row)
    names = await _names([row.initiator_user_id])
    return _summary(row, viewer, decided_by, names)


def _summary(row: ActionRequest, viewer: Viewer, decided_by: set[str], names) -> dict:
    customer = row.interaction.customer if row.interaction_id else None
    return {
        "id": str(row.id),
        "code": row.definition.code if row.definition_id else "",
        "status": row.status,
        "amount": str(row.amount),
        "currency": row.currency,
        "interaction_id": str(row.interaction_id),
        "created_at": row.created_at,
        "expires_at": expires_at(row),
        "initiated_by": row.initiated_by,
        "initiator_user_id": (
            str(row.initiator_user_id) if row.initiator_user_id else None
        ),
        "initiator_name": names.get(str(row.initiator_user_id), ""),
        "customer_name": customer.display_name if customer else "",
        "required_roles": required_roles(row),
        "awaiting_me": awaiting(row, viewer, decided_by),
    }


async def action_detail(row: ActionRequest, viewer: Viewer) -> dict:
    decisions = await approval_decision_repository.for_request(row)
    names = await _names(
        [row.initiator_user_id, *(item.approver_id for item in decisions)]
    )
    decided_by = {str(item.approver_id) for item in decisions}
    summary = await interaction_summary_repository.latest_texts(row.interaction_id)
    reason = (row.payload or {}).get("reason")
    return {
        **_summary(row, viewer, decided_by, names),
        "policy_version": (row.policy_snapshot or {}).get("policy_version"),
        "customer_verified": bool(row.interaction.customer_verified),
        "request_reason": reason if isinstance(reason, str) else "",
        "conversation_summary": (summary[0] or summary[1]) if summary else "",
        "channel": row.interaction.channel,
        "decisions": [_decision(item, names) for item in decisions],
    }


def _decision(item: ApprovalDecision, names: dict[str, str]) -> dict:
    return {
        "approver_id": str(item.approver_id),
        "approver_name": names.get(str(item.approver_id), ""),
        "role": item.role,
        "decision": item.decision,
        "decided_at": item.decided_at,
        "reason": item.reason,
        "channel": item.channel,
        "step_up_method": item.step_up_method,
    }

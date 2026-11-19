"""Small helpers for action HTTP views."""

from typing import Any

from apps.actions.models import ActionRequest
from apps.common.permissions import Permission
from apps.common.security import SecurityContext


def require_list_permission(auth: SecurityContext) -> None:
    if (
        auth.has_permission(Permission.APPROVALS_DECIDE)
        or auth.has_permission(Permission.APPROVALS_CREATE)
        or auth.has_permission(Permission.AUDIT_READ)
    ):
        return
    auth.require(Permission.APPROVALS_DECIDE)


async def action_detail(row: ActionRequest) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "code": row.definition.code if row.definition_id else "",
        "status": row.status,
        "amount": str(row.amount),
        "currency": row.currency,
        "interaction_id": str(row.interaction_id),
        "initiator_user_id": (
            str(row.initiator_user_id) if row.initiator_user_id else None
        ),
        "initiated_by": row.initiated_by,
        "required_roles": list((row.policy_snapshot or {}).get("roles") or []),
        "policy_version": (row.policy_snapshot or {}).get("policy_version"),
        "decisions": [
            {
                "approver_id": str(item.approver_id),
                "role": item.role,
                "decision": item.decision,
            }
            async for item in row.decisions.all()
        ],
    }


def action_summary(row: ActionRequest) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "code": row.definition.code,
        "amount": str(row.amount),
        "currency": row.currency,
        "status": row.status,
        "interaction_id": str(row.interaction_id),
        "created_at": row.created_at,
    }

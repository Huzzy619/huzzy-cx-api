"""Small helpers for action HTTP views: permissions and the typed approval rows."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from apps.actions.models import ActionRequest, ApprovalDecision
from apps.common.permissions import Permission
from apps.common.security import SecurityContext
from apps.identity.models import User
from apps.interactions.models import InteractionSummary


def require_list_permission(auth: SecurityContext) -> None:
    if (
        auth.has_permission(Permission.APPROVALS_DECIDE)
        or auth.has_permission(Permission.APPROVALS_CREATE)
        or auth.has_permission(Permission.AUDIT_READ)
    ):
        return
    auth.require(Permission.APPROVALS_DECIDE)


@dataclass(frozen=True)
class Viewer:
    """Who is looking, to work out ``awaiting_me``."""

    user_id: str | None
    role: str | None

    @classmethod
    def of(cls, auth: SecurityContext) -> Viewer:
        return cls(user_id=str(auth.user_id) if auth.user_id else None, role=auth.role)


def required_roles(row: ActionRequest) -> list[str]:
    return list((row.policy_snapshot or {}).get("roles") or [])


def expires_at(row: ActionRequest) -> datetime | None:
    hours = (row.policy_snapshot or {}).get("sla_hours")
    return row.created_at + timedelta(hours=int(hours)) if hours else None


def awaiting(row: ActionRequest, viewer: Viewer, decided_by: set[str]) -> bool:
    """The viewer may decide now: pending, their role is needed, not the
    initiator (separation of duties), and they haven't decided yet."""

    return (
        row.status == ActionRequest.Status.PENDING_APPROVAL
        and viewer.role in required_roles(row)
        and viewer.user_id is not None
        and viewer.user_id != str(row.initiator_user_id or "")
        and viewer.user_id not in decided_by
    )


async def _names(user_ids) -> dict[str, str]:
    ids = {uid for uid in user_ids if uid}
    if not ids:
        return {}
    return {
        str(pk): name
        async for pk, name in User.objects.filter(pk__in=ids).values_list(
            "id", "full_name"
        )
    }


async def action_summary(row: ActionRequest, viewer: Viewer) -> dict:
    decided_by = {
        str(uid) async for uid in row.decisions.values_list("approver_id", flat=True)
    }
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
    decisions = [item async for item in row.decisions.order_by("decided_at")]
    names = await _names(
        [row.initiator_user_id, *(item.approver_id for item in decisions)]
    )
    decided_by = {str(item.approver_id) for item in decisions}
    summary = await (
        InteractionSummary.objects.filter(interaction_id=row.interaction_id)
        .order_by("-version")
        .values_list("executive_summary", "summary")
        .afirst()
    )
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

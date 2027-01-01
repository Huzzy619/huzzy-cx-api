"""The typed approval rows (summary and detail) the desk and live feed show."""

from __future__ import annotations

from apps.actions.models import ActionRequest, ApprovalDecision
from apps.actions.repositories import approval_decision_repository
from apps.actions.utils import (
    Viewer,
    awaiting,
    expires_at,
    required_roles,
    spoken_reference,
)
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


async def action_summaries(rows: list[ActionRequest], viewer: Viewer) -> list[dict]:
    """``action_summary`` for a page of rows, in two queries for all of them."""

    decided_by = await approval_decision_repository.approver_ids_by_request(
        [row.id for row in rows]
    )
    names = await _names(row.initiator_user_id for row in rows)
    return [_summary(row, viewer, decided_by.get(row.id, set()), names) for row in rows]


def _summary(row: ActionRequest, viewer: Viewer, decided_by: set[str], names) -> dict:
    """The fields both the approvals list and the detail page show, for this viewer."""

    interaction = row.interaction
    customer = interaction.customer if interaction is not None else None
    return {
        "id": str(row.id),
        "reference": spoken_reference(row.id),
        "code": row.definition.code if row.definition_id else "",
        "status": row.status,
        "amount": str(row.amount),
        "currency": row.currency,
        "interaction_id": str(row.interaction_id) if row.interaction_id else "",
        # "Requested via Ask Kora" in the approvals lists (AK08).
        "origin": row.origin,
        # An Ask Kora plan step: the change, in plain words.
        "change": str((row.payload or {}).get("description") or ""),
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
    """One approval request with everything its page shows.

    Names for the person who asked and everyone who decided are loaded in one
    query. The policy fields come from the snapshot taken when the action was
    submitted, so a later policy change does not alter what an old request shows.
    """

    decisions = await approval_decision_repository.for_request(row)
    names = await _names(
        [row.initiator_user_id, *(item.approver_id for item in decisions)]
    )
    decided_by = {str(item.approver_id) for item in decisions}

    summary = (
        await interaction_summary_repository.latest_texts(row.interaction_id)
        if row.interaction_id
        else None
    )

    # Ask Kora steps carry the plan's "why" as their reason.
    reason = (row.payload or {}).get("reason") or (row.payload or {}).get("rationale")

    return {
        **_summary(row, viewer, decided_by, names),
        "policy_version": (row.policy_snapshot or {}).get("policy_version"),
        "customer_verified": bool(
            row.interaction is not None and row.interaction.customer_verified
        ),
        "request_reason": reason if isinstance(reason, str) else "",
        "conversation_summary": (summary[0] or summary[1]) if summary else "",
        "channel": row.interaction.channel if row.interaction is not None else "",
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

"""Approvals reach approvers wherever they are (M10, MOB-BE-24 / MOB-BE-51).

When a high-risk action starts waiting for a decision, every *eligible* approver
(active member in a required role, not the person who asked) gets:

- an inbox item and a time-sensitive push with Review / Reject buttons, which
  collapses by request so a phone never shows two for the same request;
- an ``approval.created`` frame, if their app or console is open.

Each decision sends ``approval.decided`` to the same roles. Once the request
stops waiting (approved, rejected or expired), the push on other approvers'
phones is replaced with a quiet "decided" one and their inbox items are read.

Frames go to one group per approver role, joined by roles that may decide.
"""

from __future__ import annotations

import logging
from datetime import timedelta

from django.utils import timezone

from apps.actions.models import ActionRequest, ApprovalDecision
from apps.actions.services.approval_rows import action_summary
from apps.actions.services.ledger import load_request
from apps.actions.utils import Viewer, required_roles
from apps.common.permissions import Permission, permissions_for_role
from apps.common.ws.publish import apublish

logger = logging.getLogger(__name__)

PENDING_EVENT = "high_risk_action.pending_approval"


def approvals_group(organisation_id, role: str) -> str:
    return f"org.{organisation_id}.approvals.{role}"


def can_decide(role: str | None) -> bool:
    return Permission.APPROVALS_DECIDE in permissions_for_role(role)


async def eligible_approvers(row: ActionRequest) -> list:
    """User ids that may still decide: required role, active, not the initiator,
    not already decided."""

    from apps.identity.models import OrganisationMembership

    decided = {uid async for uid in row.decisions.values_list("approver_id", flat=True)}

    users = OrganisationMembership.objects.filter(
        organisation_id=row.organisation_id,
        role__in=required_roles(row),
        status=OrganisationMembership.Status.ACTIVE,
    ).values_list("user_id", flat=True)

    return [
        uid
        async for uid in users
        if uid != row.initiator_user_id and uid not in decided
    ]


async def _to_approvers(row: ActionRequest, frame: str, payload: dict) -> None:
    for role in required_roles(row):
        await apublish(approvals_group(row.organisation_id, role), frame, payload)


# --- A request starts waiting -------------------------------------------------------


async def notify_pending(*, request_id, organisation_id) -> int:
    """Inbox + push + frame for every eligible approver. Returns how many."""

    from apps.notifications.models import NotificationInboxItem
    from apps.notifications.services.delivery.dispatch import deliver_notification

    row = await load_request(request_id=request_id, organisation_id=organisation_id)
    if row.status != ActionRequest.Status.PENDING_APPROVAL:
        return 0

    summary = await action_summary(row, Viewer(user_id=None, role=None))
    await _to_approvers(row, "approval.created", summary)

    title, body = _words(row, summary)
    rules = await _rules_by_role(row)
    users = await eligible_approvers(row)
    roles = await _roles_of(row, users)
    for user_id in users:
        item = await NotificationInboxItem.objects.acreate(
            organisation_id=row.organisation_id,
            user_id=user_id,
            # The org's rule for this role (if any) adds its channels, e.g. email.
            rule=rules.get(roles.get(user_id)),
            title=title,
            body=body,
            payload={"event_type": PENDING_EVENT, "request_id": str(row.id)},
            expires_at=summary["expires_at"] or timezone.now() + timedelta(days=1),
        )
        try:
            await deliver_notification(
                inbox_item_id=item.id, organisation_id=row.organisation_id
            )
        except Exception:  # noqa: BLE001 - one approver's phone never blocks the rest
            logger.warning("approval push failed request=%s", row.id)

    logger.info("approval requested request=%s approvers=%s", row.id, len(users))
    return len(users)


def _words(row: ActionRequest, summary: dict) -> tuple[str, str]:
    """Shown only to approvers who opted in to lock-screen details."""

    who = (
        "Kora AI"
        if row.initiated_by == ActionRequest.Initiator.AI_AGENT
        else summary["initiator_name"] or "An agent"
    )

    if row.origin == ActionRequest.Origin.ASK_KORA:
        # A step of someone's Ask Kora plan: no money, just the change.
        change = (row.payload or {}).get("description") or "a change"
        return f"Approve: {change}?", f"Requested by {who} via Ask Kora."

    action = (summary["code"] or "action").replace("_", " ")
    title = f"Approve {action} of {_money(row.amount, row.currency)}?"

    return title, f"Requested by {who}. Review it in Kora."


CURRENCY_SYMBOL = {"NGN": "₦", "USD": "$", "GBP": "£", "EUR": "€"}


def _money(amount, currency: str) -> str:
    """₦45,000 or ₦45,000.50; other currencies get their code."""

    whole = amount == int(amount)
    number = f"{amount:,.0f}" if whole else f"{amount:,.2f}"
    symbol = CURRENCY_SYMBOL.get(currency)

    return f"{symbol}{number}" if symbol else f"{currency} {number}"


async def _rules_by_role(row: ActionRequest) -> dict:
    from apps.notifications.models import NotificationRule

    rules = NotificationRule.objects.filter(
        organisation_id=row.organisation_id, event_type=PENDING_EVENT, is_active=True
    )
    return {(rule.recipient or {}).get("role"): rule async for rule in rules}


async def _roles_of(row: ActionRequest, users: list) -> dict:
    from apps.identity.models import OrganisationMembership

    return {
        uid: role
        async for uid, role in OrganisationMembership.objects.filter(
            organisation_id=row.organisation_id, user_id__in=users
        ).values_list("user_id", "role")
    }


# --- A decision is made -------------------------------------------------------------


async def notify_decided(*, request_id, organisation_id, decided_by=None) -> None:
    """Frame for every approver; once it stops waiting, replace the pushes."""

    from apps.notifications.models import NotificationInboxItem
    from apps.notifications.services.delivery.push import push_approval_closed

    row = await load_request(request_id=request_id, organisation_id=organisation_id)
    latest = (
        await row.decisions.select_related("approver").order_by("-decided_at").afirst()
    )
    await _to_approvers(row, "approval.decided", _decided_payload(row, latest))

    if row.status == ActionRequest.Status.PENDING_APPROVAL:
        return

    open_items = NotificationInboxItem.objects.filter(
        organisation_id=row.organisation_id,
        payload__event_type=PENDING_EVENT,
        payload__request_id=str(row.id),
        read_at__isnull=True,
    )

    users = {uid async for uid in open_items.values_list("user_id", flat=True)}
    await open_items.aupdate(read_at=timezone.now())

    for user_id in users:
        if str(user_id) == str(decided_by):
            continue  # their own phone already knows
        await push_approval_closed(
            user_id=user_id,
            organisation_id=row.organisation_id,
            request_id=row.id,
            title=_closed_title(row, latest),
        )


def _decided_payload(row: ActionRequest, latest: ApprovalDecision | None) -> dict:
    return {
        "id": str(row.id),
        "status": row.status,
        "decision": latest.decision if latest else None,
        "approver_name": latest.approver.full_name if latest else "",
        "role": latest.role if latest else "",
        "decided_at": latest.decided_at.isoformat() if latest else None,
    }


def _closed_title(row: ActionRequest, latest: ApprovalDecision | None) -> str:
    if latest is None:
        return "Approval closed"

    name = latest.approver.full_name.split(" ")[0] if latest.approver.full_name else ""
    verb = "Rejected" if row.status == ActionRequest.Status.REJECTED else "Approved"

    return f"{verb} by {name}" if name else verb

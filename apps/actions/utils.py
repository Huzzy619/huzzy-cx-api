"""Small helpers for action HTTP views: permissions and the typed approval rows."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from apps.actions.models import ActionRequest
from apps.common.client import client_for
from apps.common.permissions import Permission
from apps.common.security import SecurityContext

STEP_UP_HEADER = "X-Kora-Step-Up"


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


def spoken_reference(request_id) -> str:
    """Eight digits a caller can write down, worked out from the request's ID.

    It is for people to quote and search by; the ID stays the key.
    """

    digits = f"{UUID(str(request_id)).int % 10**8:08d}"
    return f"{digits[:4]}-{digits[4:]}"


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


@dataclass(frozen=True)
class DecisionClient:
    """What the view knows about the caller's app and step-up token."""

    is_mobile: bool
    step_up_token: str | None
    user_id: str | None
    organisation_id: str
    device_session_id: str | None


def decision_client(request) -> DecisionClient:
    return DecisionClient(
        is_mobile=client_for(request).is_mobile,
        step_up_token=request.headers.get(STEP_UP_HEADER),
        user_id=request.auth.user_id,
        organisation_id=request.auth.organisation_id,
        device_session_id=request.auth.device_session_id,
    )

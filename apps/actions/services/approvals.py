"""HTTP operations for high-risk action requests: submit, list, read, decide."""

from decimal import Decimal
from typing import Any

from ninja.errors import HttpError

from apps.actions.models import ActionRequest, ApprovalDecision
from apps.actions.repositories import action_request_repository
from apps.actions.schemas import DecideIn, SubmitIn
from apps.actions.services.approval_rows import action_detail, action_summaries
from apps.actions.services.decisions import (
    DecisionAudit,
    approve_action,
    reject_action,
)
from apps.actions.services.ledger import load_request
from apps.actions.services.submit import submit_action
from apps.actions.utils import DecisionClient, Viewer
from apps.common.base_service import BaseService
from apps.common.exceptions import KoraError
from apps.common.http import kora_http
from apps.common.pagination import PagedRows
from apps.identity.services.factors.step_up import use_step_up

DECIDED = (
    ActionRequest.Status.APPROVED,
    ActionRequest.Status.EXECUTING,
    ActionRequest.Status.SUCCEEDED,
    ActionRequest.Status.FAILED,
    ActionRequest.Status.UNKNOWN,
    ActionRequest.Status.REJECTED,
)


class SubmitHighRiskActionService(BaseService):
    def __init__(
        self,
        *,
        organisation_id,
        user_id,
        is_service: bool,
        viewer: Viewer,
        payload: SubmitIn,
    ):
        self.organisation_id = organisation_id
        self.user_id = user_id
        self.is_service = is_service
        self.viewer = viewer
        self.payload = payload

    async def process(self, *args: Any, **kwargs: Any) -> dict:
        payload = self.payload

        try:
            amount = Decimal(payload.amount)
        except Exception as exc:
            raise HttpError(400, "Amount is not a decimal.") from exc

        row = await submit_action(
            organisation_id=self.organisation_id,
            interaction_id=payload.interaction_id,
            code=payload.code,
            amount=amount,
            payload=payload.payload,
            user_id=self.user_id,
            initiated_by=payload.initiated_by,
            is_service=self.is_service,
        )

        row = await load_request(
            request_id=row.id, organisation_id=self.organisation_id
        )

        return await action_detail(row, self.viewer)


class ListActionsService(BaseService):
    """Newest first. ``pending`` is what still waits; ``decided`` is the rest."""

    def __init__(self, *, organisation_id, status: str, viewer: Viewer):
        self.organisation_id = organisation_id
        self.status = status
        self.viewer = viewer

    async def process(self, *args: Any, **kwargs: Any) -> PagedRows:
        statuses = None

        if self.status == "pending":
            statuses = (ActionRequest.Status.PENDING_APPROVAL,)
        elif self.status == "decided":
            statuses = DECIDED

        return PagedRows(
            action_request_repository.for_organisation(
                self.organisation_id, statuses=statuses
            ),
            build=lambda rows: action_summaries(rows, self.viewer),
        )


class GetActionService(BaseService):
    def __init__(self, *, organisation_id, request_id, viewer: Viewer):
        self.organisation_id = organisation_id
        self.request_id = request_id
        self.viewer = viewer

    async def process(self, *args: Any, **kwargs: Any) -> dict:
        row = await load_request(
            request_id=self.request_id,
            organisation_id=self.organisation_id,
        )
        return await action_detail(row, self.viewer)


async def _audit(
    client: DecisionClient, decision: str, body: DecideIn
) -> DecisionAudit:
    """The web decides as before. The phone must spend a step-up token."""

    reason = body.reason.strip()

    if not client.is_mobile:
        return DecisionAudit(reason=reason)

    step_up = await use_step_up(
        client.step_up_token,
        user_id=client.user_id,
        organisation_id=client.organisation_id,
        device_session_id=client.device_session_id,
        decision=decision,
    )

    channel = (
        ApprovalDecision.Channel.NOTIFICATION
        if body.from_notification
        else ApprovalDecision.Channel.APP
    )

    return DecisionAudit(
        channel=channel,
        step_up_method=step_up.method,
        device_session_id=step_up.device_session_id,
        reason=reason,
    )


class DecideActionService(BaseService):
    """Approve or reject one request.

    A step-up refusal keeps its ``KoraError`` code for the app; errors from the
    decision itself become plain HTTP errors, as the desk expects.
    """

    def __init__(
        self,
        *,
        decision: str,
        request_id,
        client: DecisionClient,
        body: DecideIn,
    ):
        self.decision = decision
        self.request_id = request_id
        self.client = client
        self.body = body

    async def process(self, *args: Any, **kwargs: Any):
        audit = await _audit(self.client, self.decision, self.body)
        decide = approve_action if self.decision == "approve" else reject_action

        try:
            return await decide(
                request_id=self.request_id,
                organisation_id=self.client.organisation_id,
                user_id=self.client.user_id,
                audit=audit,
            )
        except KoraError as exc:
            raise kora_http(exc) from exc

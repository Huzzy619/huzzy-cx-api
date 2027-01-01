"""Database access for approval requests, decisions and action definitions."""

from collections import defaultdict
from uuid import UUID

from django.db.models import QuerySet

from apps.actions.models import ActionRequest, ApprovalDecision
from apps.common.base_repository import BaseRepository


class ActionRequestRepository(BaseRepository[ActionRequest]):
    model = ActionRequest

    def for_organisation(
        self, organisation_id, *, statuses=None
    ) -> QuerySet[ActionRequest]:
        """Newest first, with the definition, interaction and customer loaded."""

        rows = self.filter(
            organisation_id=organisation_id,
            related_objects=["definition", "interaction", "interaction__customer"],
        )

        if statuses is not None:
            rows = rows.filter(status__in=statuses)

        return rows.order_by("-created_at")


class ApprovalDecisionRepository(BaseRepository[ApprovalDecision]):
    model = ApprovalDecision

    async def approver_ids_for(self, action_request: ActionRequest) -> set[str]:
        return {
            str(uid)
            async for uid in action_request.decisions.values_list(
                "approver_id", flat=True
            )
        }

    async def approver_ids_by_request(self, request_ids) -> dict[UUID, set[str]]:
        """``{request id: ids of the people who decided}`` for several requests."""

        found: dict[UUID, set[str]] = defaultdict(set)
        async for request_id, approver_id in self.filter(
            request_id__in=request_ids
        ).values_list("request_id", "approver_id"):
            found[request_id].add(str(approver_id))

        return found

    async def for_request(
        self, action_request: ActionRequest
    ) -> list[ApprovalDecision]:
        return [item async for item in action_request.decisions.order_by("decided_at")]


action_request_repository = ActionRequestRepository()
approval_decision_repository = ApprovalDecisionRepository()

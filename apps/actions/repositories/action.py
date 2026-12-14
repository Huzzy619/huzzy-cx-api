from apps.actions.models import ActionRequest, ApprovalDecision
from apps.common.base_repository import BaseRepository


class ActionRequestRepository(BaseRepository[ActionRequest]):
    model = ActionRequest

    async def for_organisation(
        self, organisation_id, *, statuses=None
    ) -> list[ActionRequest]:
        """Newest first, with the definition, interaction and customer loaded."""

        rows = self.filter(
            organisation_id=organisation_id,
            related_objects=["definition", "interaction", "interaction__customer"],
        )
        if statuses is not None:
            rows = rows.filter(status__in=statuses)
        return [row async for row in rows.order_by("-created_at")]


class ApprovalDecisionRepository(BaseRepository[ApprovalDecision]):
    model = ApprovalDecision

    async def approver_ids_for(self, action_request: ActionRequest) -> set[str]:
        return {
            str(uid)
            async for uid in action_request.decisions.values_list(
                "approver_id", flat=True
            )
        }

    async def for_request(
        self, action_request: ActionRequest
    ) -> list[ApprovalDecision]:
        return [item async for item in action_request.decisions.order_by("decided_at")]


action_request_repository = ActionRequestRepository()
approval_decision_repository = ApprovalDecisionRepository()

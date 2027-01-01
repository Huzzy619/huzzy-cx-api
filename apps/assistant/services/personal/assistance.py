"""Suggested questions per page and feedback on answers (ASK-UX-16, 23)."""

from typing import Any

from django.utils import timezone

from apps.assistant.context import pages
from apps.assistant.models import AssistantMessage
from apps.assistant.repositories.assistant import assistant_message_repository
from apps.common.base_service import BaseService
from apps.common.exceptions import NotFoundError
from apps.common.security import SecurityContext


class SuggestionsService(BaseService):
    """The page's suggested questions this user can ask: a suggestion that
    needs a tool they lack is left out."""

    def __init__(self, *, principal: SecurityContext, page: str | None):
        self.principal = principal
        self.page = page

    async def process(self, *args: Any, **kwargs: Any) -> dict:
        from apps.assistant.tools import registry

        return pages.suggestions(self.page, set(registry.permitted(self.principal)))


class AnswerFeedbackService(BaseService):
    """Rate one of the user's own answers; a new rating replaces the last."""

    def __init__(
        self,
        *,
        organisation_id,
        user_id,
        message_id: str,
        rating: str,
        reason: str = "",
        comment: str = "",
    ):
        self.owner = {"organisation_id": organisation_id, "user_id": user_id}
        self.message_id = message_id
        self.rating = rating
        self.reason = reason
        self.comment = comment

    async def process(self, *args: Any, **kwargs: Any) -> AssistantMessage:
        message = await assistant_message_repository.answer_of(
            **self.owner, message_id=self.message_id
        )
        if message is None:
            raise NotFoundError("Answer not found.")

        message.rating = self.rating
        message.feedback_reason = self.reason
        message.feedback_comment = self.comment
        message.feedback_at = timezone.now()
        await message.asave(
            update_fields=[
                "rating",
                "feedback_reason",
                "feedback_comment",
                "feedback_at",
                "updated_at",
            ]
        )

        return message


class AskKoraUsageService(BaseService):
    """Ask Kora credits per day, for the billing page (AK09)."""

    def __init__(self, *, organisation_id, days: int):
        self.organisation_id = organisation_id
        self.days = max(1, min(days, 90))

    async def process(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        from apps.assistant.services.runs import metering
        from apps.organisations.repositories.organisation import (
            organisation_repository,
        )

        organisation = await organisation_repository.aget(id=self.organisation_id)

        return await metering.credits_by_day(
            self.organisation_id, days=self.days, zone=organisation.timezone or "UTC"
        )

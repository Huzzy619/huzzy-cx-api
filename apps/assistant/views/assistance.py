"""Ask Kora helpers around a conversation: suggested questions for a page
and feedback on answers. Logic: ``services/personal/assistance.py``."""

from ninja import Router

from apps.assistant.schemas import (
    AskKoraUsageOut,
    FeedbackIn,
    FeedbackOut,
    SuggestionsOut,
)
from apps.assistant.services.personal.assistance import (
    AnswerFeedbackService,
    AskKoraUsageService,
    SuggestionsService,
)
from apps.assistant.utils import thread_owner
from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer, require_permission

router = Router(tags=["assistant"], auth=UniversalAuthBearer())


@router.get("/suggestions", response=SuggestionsOut)
@require_permission(Permission.ASSISTANT_USE)
async def suggestions(request, page: str | None = None):
    """Up to three first questions and three follow-ups for a page key from
    ``assistant-pages.json``, limited to what this user can ask.

    Used by: web Ask Kora and the side panel; mobile Ask Kora.
    """

    return await SuggestionsService(principal=request.auth, page=page).process()


@router.post("/messages/{message_id}/feedback", response=FeedbackOut)
@require_permission(Permission.ASSISTANT_USE)
async def answer_feedback(request, message_id: str, payload: FeedbackIn):
    """Rate one of your own answers: helpful or not, with an optional reason.

    Used by: web and mobile Ask Kora, under each answer.
    """

    message = await AnswerFeedbackService(
        **thread_owner(request),
        message_id=message_id,
        rating=payload.rating,
        reason=payload.reason or "",
        comment=payload.comment,
    ).process()
    return {
        "message_id": message.message_id,
        "rating": message.rating,
        "reason": message.feedback_reason,
    }


@router.get("/usage", response=AskKoraUsageOut)
@require_permission(Permission.BILLING_READ)
async def ask_kora_usage(request, days: int = 14):
    """Ask Kora credits per day, for the billing page.

    Used by: web Settings > Billing.
    """

    return await AskKoraUsageService(
        organisation_id=request.auth.organisation_id, days=days
    ).process()

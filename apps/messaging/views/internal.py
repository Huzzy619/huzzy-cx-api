"""Internal routes for DigitalAgentWorkflow: each one is one of its steps."""

from ninja import Router

from apps.common.exceptions import KoraError
from apps.common.http import kora_http
from apps.common.org_path import require_body_matches_path
from apps.interactions.permissions import TemporalWorkerAuth
from apps.messaging.schemas import CloseInput, ConversationInput, TurnInput
from apps.messaging.services.text_agent.closing import (
    OfferToPeopleService,
    close_conversation,
)
from apps.messaging.services.text_agent.turn import (
    AnswerCustomerService,
    GiveUpTurnService,
)

router = Router(tags=["messaging-internal"], auth=TemporalWorkerAuth())


@router.post("/turn", response={200: dict})
async def answer_customer(request, payload: TurnInput):
    """Write and send the AI agent's reply to a customer's message.

    The turn key stops a retry answering twice.

    Used by: the Temporal worker's messaging workflow. Shown in Omnichannel.
    """

    require_body_matches_path(request, payload.organisation_id)
    try:
        return await AnswerCustomerService().process(
            organisation_id=payload.organisation_id,
            interaction_id=payload.interaction_id,
            turn_key=payload.turn_key,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc


@router.post("/turn-failed", response={200: dict})
async def give_up_turn(request, payload: TurnInput):
    """Apologise and hand over when the AI agent couldn't answer after several tries.

    Used by: the Temporal worker's messaging workflow.
    """

    require_body_matches_path(request, payload.organisation_id)
    try:
        return await GiveUpTurnService().process(
            organisation_id=payload.organisation_id,
            interaction_id=payload.interaction_id,
            turn_key=payload.turn_key,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc


@router.post("/offer", response={200: dict})
async def offer_to_people(request, payload: ConversationInput):
    """Offer a waiting conversation to the people who can take it.

    Used by: the Temporal worker. The offer shows in Omnichannel and the mobile
    Desk.
    """

    require_body_matches_path(request, payload.organisation_id)
    try:
        return await OfferToPeopleService().process(
            organisation_id=payload.organisation_id,
            interaction_id=payload.interaction_id,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc


@router.post("/close", response={200: dict})
async def close(request, payload: CloseInput):
    """End a messaging conversation, such as one that went quiet.

    Used by: the Temporal worker's messaging workflow.
    """

    require_body_matches_path(request, payload.organisation_id)
    return await close_conversation(
        organisation_id=payload.organisation_id,
        interaction_id=payload.interaction_id,
        reason=payload.reason,
    )

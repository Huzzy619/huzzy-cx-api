"""Service-token interaction spine used by later voice and workflow adapters."""

from uuid import UUID

from ninja import Router

from apps.common.security import UniversalAuthBearer
from apps.interactions.schemas import (
    InteractionCreatedOut,
    InteractionCreateIn,
    InteractionEventIn,
    InteractionStatusIn,
)
from apps.interactions.services.lifecycle.foundation import (
    AppendInteractionEventService,
    CreateInitiatedInteractionService,
    TransitionInteractionStatusService,
)
from apps.interactions.utils import created_interaction_out, require_service

router = Router(tags=["internal-interactions"], auth=UniversalAuthBearer())


@router.post("", response=InteractionCreatedOut)
async def create_interaction(request, payload: InteractionCreateIn):
    """Open a conversation record for work that began outside the console.

    Used by: services with a service token. Nothing in this repository calls it now.
    """

    context = require_service(request)
    interaction = await CreateInitiatedInteractionService(
        context=context,
        channel=payload.channel,
        direction=payload.direction,
        customer_ref=payload.customer_ref,
        assigned_user_id=payload.assigned_user_id,
        metadata=payload.metadata,
    ).process()
    return created_interaction_out(interaction)


@router.post("/{interaction_id}/events", response=InteractionCreatedOut)
async def post_event(request, interaction_id: UUID, payload: InteractionEventIn):
    """Add an event to a conversation's history.

    Used by: services with a service token. Nothing in this repository calls it now.
    """

    context = require_service(request)
    event = await AppendInteractionEventService(
        context=context,
        interaction_id=interaction_id,
        event_type=payload.event_type,
        payload=payload.payload,
        actor=payload.actor,
    ).process()
    return created_interaction_out(event.interaction)


@router.patch("/{interaction_id}/status", response=InteractionCreatedOut)
async def patch_status(request, interaction_id: UUID, payload: InteractionStatusIn):
    """Move a conversation to its next status.

    A change the lifecycle doesn't allow is refused.

    Used by: services with a service token. Nothing in this repository calls it now.
    """

    context = require_service(request)
    interaction = await TransitionInteractionStatusService(
        context=context,
        interaction_id=interaction_id,
        target_status=payload.status,
    ).process()
    return created_interaction_out(interaction)

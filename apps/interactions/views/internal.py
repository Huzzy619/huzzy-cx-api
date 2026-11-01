"""Service-token interaction spine used by later voice and workflow adapters."""

from __future__ import annotations

from uuid import UUID

from ninja import Router, Schema
from ninja.errors import HttpError

from apps.common.security import SecurityContext, UniversalAuthBearer
from apps.interactions.services.foundation import (
    AppendInteractionEventService,
    CreateInitiatedInteractionService,
    TransitionInteractionStatusService,
)

router = Router(tags=["internal-interactions"], auth=UniversalAuthBearer())


class InteractionCreateIn(Schema):
    channel: str
    direction: str
    customer_ref: str = ""
    assigned_user_id: UUID | None = None
    metadata: dict = {}


class InteractionEventIn(Schema):
    event_type: str
    payload: dict = {}
    actor: str = ""


class InteractionStatusIn(Schema):
    status: str


class InteractionCreatedOut(Schema):
    id: UUID
    status: str
    correlation_id: str
    organisation_id: UUID
    channel: str
    direction: str


def _require_service(request) -> SecurityContext:
    context = request.auth
    if context is None or not context.is_service or context.role != "service_account":
        raise HttpError(403, "Service credentials required.")
    return context


def _created(interaction) -> InteractionCreatedOut:
    return InteractionCreatedOut(
        id=interaction.id,
        status=interaction.status,
        correlation_id=interaction.correlation_ref,
        organisation_id=interaction.organisation_id,
        channel=interaction.channel,
        direction=interaction.direction,
    )


@router.post("", response=InteractionCreatedOut)
async def create_interaction(request, payload: InteractionCreateIn):
    context = _require_service(request)
    interaction = await CreateInitiatedInteractionService(
        context=context,
        channel=payload.channel,
        direction=payload.direction,
        customer_ref=payload.customer_ref,
        assigned_user_id=payload.assigned_user_id,
        metadata=payload.metadata,
    ).process()
    return _created(interaction)


@router.post("/{interaction_id}/events", response=InteractionCreatedOut)
async def post_event(request, interaction_id: UUID, payload: InteractionEventIn):
    context = _require_service(request)
    event = await AppendInteractionEventService(
        context=context,
        interaction_id=interaction_id,
        event_type=payload.event_type,
        payload=payload.payload,
        actor=payload.actor,
    ).process()
    return _created(event.interaction)


@router.patch("/{interaction_id}/status", response=InteractionCreatedOut)
async def patch_status(request, interaction_id: UUID, payload: InteractionStatusIn):
    context = _require_service(request)
    interaction = await TransitionInteractionStatusService(
        context=context,
        interaction_id=interaction_id,
        target_status=payload.status,
    ).process()
    return _created(interaction)

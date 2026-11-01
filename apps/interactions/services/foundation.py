"""Pilot interaction create, append, and status paths.

The row, its append-only event, and the outbox row are written in one
database transaction. Nothing outside the database runs inside that
transaction.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from asgiref.sync import sync_to_async
from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from ninja.errors import HttpError

from apps.common.base_service import BaseService
from apps.common.outbox import write_outbox_event
from apps.common.security import SecurityContext
from apps.identity.models import OrganisationMembership
from apps.identity.repositories import membership_repository
from apps.interactions.models import Interaction, InteractionEvent
from apps.interactions.repositories import (
    interaction_event_repository,
    interaction_repository,
)
from apps.interactions.services.events import STATUS_EVENT_TYPES
from apps.interactions.state import validate_transition
from apps.organisations.models import Organisation

logger = logging.getLogger(__name__)


def _organisation(context: SecurityContext) -> Organisation:
    return get_object_or_404(Organisation, pk=context.organisation_id)


def _locked_interaction(context: SecurityContext, interaction_id) -> Interaction:
    interaction = interaction_repository.lock(
        organisation_id=context.organisation_id, pk=interaction_id
    ).first()
    if interaction is None:
        from django.http import Http404

        raise Http404
    return interaction


def _log_write(*, interaction: Interaction, user_id, event: str) -> None:
    logger.info(
        "%s correlation_id=%s organisation_id=%s user_id=%s",
        event,
        interaction.correlation_ref,
        interaction.organisation_id,
        user_id or "",
    )


@transaction.atomic
def create_initiated_interaction(
    *,
    context: SecurityContext,
    channel: str,
    direction: str,
    customer_ref: str = "",
    assigned_user_id=None,
    metadata: dict | None = None,
) -> Interaction:
    if channel not in Interaction.Channel.values:
        raise HttpError(422, "Invalid channel.")
    if direction not in Interaction.Direction.values:
        raise HttpError(422, "Invalid direction.")

    organisation = _organisation(context)
    assigned_user = None
    if assigned_user_id:
        membership = membership_repository.filter_first(
            organisation=organisation,
            user_id=assigned_user_id,
            status=OrganisationMembership.Status.ACTIVE,
        )
        if membership is None:
            raise HttpError(404, "Assigned user was not found.")
        assigned_user = membership.user

    now = timezone.now()
    interaction = interaction_repository.create(
        organisation=organisation,
        channel=channel,
        direction=direction,
        status=Interaction.Status.INITIATED,
        customer_ref=customer_ref or "",
        assigned_user=assigned_user,
        metadata=metadata or {},
        started_at=now,
    )
    interaction_event_repository.create(
        organisation=organisation,
        interaction=interaction,
        source=InteractionEvent.Source.SYSTEM,
        source_scope=str(organisation.id),
        source_event_id=str(uuid.uuid4()),
        event_type="interaction.initiated",
        occurred_at=now,
        payload={"status": Interaction.Status.INITIATED},
    )
    write_outbox_event(
        organisation=organisation,
        aggregate_type="interaction",
        aggregate_id=interaction.id,
        event_type="interaction.initiated",
        payload={
            "channel": interaction.channel,
            "direction": interaction.direction,
            "status": interaction.status,
        },
        occurred_at=now,
        correlation_id=interaction.correlation_id,
    )
    _log_write(
        interaction=interaction,
        user_id=context.user_id,
        event="interaction.created",
    )
    return interaction


@transaction.atomic
def append_interaction_event(
    *,
    context: SecurityContext,
    interaction_id,
    event_type: str,
    payload: dict | None = None,
    actor: str = "",
) -> InteractionEvent:
    interaction = _locked_interaction(context, interaction_id)
    now = timezone.now()
    event = interaction_event_repository.create(
        organisation_id=interaction.organisation_id,
        interaction=interaction,
        source=InteractionEvent.Source.API,
        source_scope=str(interaction.organisation_id),
        source_event_id=str(uuid.uuid4()),
        event_type=event_type,
        occurred_at=now,
        payload={"actor": actor, **(payload or {})},
    )
    write_outbox_event(
        organisation=interaction.organisation,
        aggregate_type="interaction",
        aggregate_id=interaction.id,
        event_type="interaction.event_recorded",
        payload={"event_type": event_type, "actor": actor},
        occurred_at=now,
        correlation_id=interaction.correlation_id,
        causation_id=str(event.id),
    )
    _log_write(
        interaction=interaction,
        user_id=context.user_id,
        event="interaction.event_appended",
    )
    return event


@transaction.atomic
def transition_interaction_status(
    *,
    context: SecurityContext,
    interaction_id,
    target_status: str,
) -> Interaction:
    if target_status not in Interaction.Status.values:
        raise HttpError(422, "Invalid status.")
    interaction = _locked_interaction(context, interaction_id)
    validate_transition(
        current_status=interaction.status,
        target_status=target_status,
    )
    now = timezone.now()
    if interaction.status != target_status:
        interaction.status = target_status
        interaction.save(update_fields=["status", "updated_at"])
    event = interaction_event_repository.create(
        organisation_id=interaction.organisation_id,
        interaction=interaction,
        source=InteractionEvent.Source.SYSTEM,
        source_scope=str(interaction.organisation_id),
        source_event_id=str(uuid.uuid4()),
        event_type="interaction.status_changed",
        occurred_at=now,
        payload={"status": target_status},
    )
    write_outbox_event(
        organisation=interaction.organisation,
        aggregate_type="interaction",
        aggregate_id=interaction.id,
        event_type=STATUS_EVENT_TYPES.get(
            target_status, "interaction.status_changed"
        ),
        payload={"status": target_status},
        occurred_at=now,
        correlation_id=interaction.correlation_id,
        causation_id=str(event.id),
    )
    _log_write(
        interaction=interaction,
        user_id=context.user_id,
        event="interaction.status_changed",
    )
    return interaction


class CreateInitiatedInteractionService(BaseService):
    def __init__(self, **fields: Any):
        self.fields = fields

    async def process(self, *args: Any, **kwargs: Any) -> Interaction:
        return await sync_to_async(create_initiated_interaction)(**self.fields)


class AppendInteractionEventService(BaseService):
    def __init__(self, **fields: Any):
        self.fields = fields

    async def process(self, *args: Any, **kwargs: Any) -> InteractionEvent:
        return await sync_to_async(append_interaction_event)(**self.fields)


class TransitionInteractionStatusService(BaseService):
    def __init__(self, **fields: Any):
        self.fields = fields

    async def process(self, *args: Any, **kwargs: Any) -> Interaction:
        return await sync_to_async(transition_interaction_status)(**self.fields)

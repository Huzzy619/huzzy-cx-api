"""Telephony ingestion services.

This is the seam between provider-specific events and the interaction domain.
The provider adapter parses provider payloads; this service resolves the
tenant connection, creates or reconciles the interaction and delegates state
changes to ``apps.interactions.services``.
"""

from dataclasses import dataclass
from datetime import datetime

from django.db import IntegrityError, transaction
from django.utils.dateparse import parse_datetime

from apps.common.db import atomic_core
from apps.common.exceptions import NotFoundError
from apps.common.outbox import write_outbox_event
from apps.common.tenancy import assert_same_organisation
from apps.contact_centres.models import ChannelConnection
from apps.contact_centres.repositories import channel_connection_repository
from apps.interactions.models import Interaction
from apps.interactions.repositories import interaction_repository
from apps.interactions.services.lifecycle.events import (
    ApplyOutcome,
    DomainEventInput,
    apply_interaction_event,
)
from apps.telephony.ports import CanonicalVoiceEvent
from apps.voice_agents.models import VoiceSession


@dataclass(frozen=True)
class IngestOutcome:
    interaction: Interaction
    outcome: ApplyOutcome
    interaction_created: bool = False

    @property
    def accepted(self) -> bool:
        return self.outcome is not ApplyOutcome.DUPLICATE

    @property
    def duplicate(self) -> bool:
        return self.outcome is ApplyOutcome.DUPLICATE


@dataclass(frozen=True)
class IngestSummary:
    accepted: int = 0
    duplicates: int = 0
    outcomes: tuple[IngestOutcome, ...] = ()


async def ingest_provider_events(*, events: list[CanonicalVoiceEvent]) -> IngestSummary:
    accepted = 0
    duplicates = 0
    outcomes: list[IngestOutcome] = []
    for event in events:
        result = await ingest_provider_event(event=event)
        outcomes.append(result)

        if result.duplicate:
            duplicates += 1
        else:
            accepted += 1

    return IngestSummary(
        accepted=accepted, duplicates=duplicates, outcomes=tuple(outcomes)
    )


@atomic_core
def ingest_provider_event(*, event: CanonicalVoiceEvent) -> IngestOutcome:
    connection = resolve_active_voice_connection(
        provider_connection_id=event.provider_connection_id
    )
    if connection is None:
        raise NotFoundError(
            "No active voice connection for this provider account.",
            provider_connection_id=event.provider_connection_id,
        )

    interaction, created = get_or_create_interaction(
        connection=connection,
        provider_call_id=event.provider_call_id,
        from_number=event.from_number,
        to_number=event.to_number,
        causation_id=event.provider_event_id,
    )

    occurred_at = parse_datetime(event.occurred_at) if event.occurred_at else None

    result = apply_interaction_event.sync(
        interaction_id=interaction.id,
        event=DomainEventInput(
            source="provider",
            source_scope=str(connection.id),
            source_event_id=event.provider_event_id,
            event_type=event.event_type,
            occurred_at=occurred_at,
            payload=event.raw_event,
            correlation_id=interaction.correlation_id,
        ),
    )

    return IngestOutcome(
        interaction=result.interaction,
        outcome=result.outcome,
        interaction_created=created,
    )


def resolve_active_voice_connection(
    *, provider_connection_id: str
) -> ChannelConnection | None:
    """Resolve VOICE or WHATSAPP channel connections for worker initialize."""

    for channel in (
        ChannelConnection.Channel.VOICE,
        ChannelConnection.Channel.WHATSAPP,
    ):
        connection = channel_connection_repository.filter(
            provider_account_id=provider_connection_id,
            channel=channel,
            status=ChannelConnection.Status.ACTIVE,
            related_objects=["organisation", "contact_centre"],
        ).first()
        if connection is not None:
            return connection

    return None


def get_or_create_interaction(
    *,
    connection: ChannelConnection,
    provider_call_id: str,
    from_number: str | None = None,
    to_number: str | None = None,
    causation_id: str = "",
    direction: str = Interaction.Direction.INBOUND,
    is_simulation: bool = False,
    metadata: dict | None = None,
) -> tuple[Interaction, bool]:
    """Idempotently resolve the interaction for a provider call.

    Safe to call from both the telephony webhook path and the voice worker's
    session-initialisation path.
    """

    channel = connection.channel
    if channel not in {Interaction.Channel.VOICE, Interaction.Channel.WHATSAPP}:
        channel = Interaction.Channel.VOICE

    return _find_or_create_interaction(
        connection=connection,
        provider_call_id=provider_call_id,
        event_type="interaction.created",
        causation_id=causation_id,
        verify_tenancy=True,
        channel=channel,
        direction=direction,
        status=Interaction.Status.CREATED,
        from_number=from_number or "",
        to_number=to_number or connection.inbound_number,
        is_simulation=is_simulation,
        metadata=metadata or {},
    )


def open_inbound_interaction(
    *,
    connection: ChannelConnection,
    provider_call_id: str,
    channel: str,
    from_number: str,
    to_number: str,
    causation_id: str,
) -> tuple[Interaction, bool]:
    """Idempotently record a call that a provider webhook reports as arriving."""

    return _find_or_create_interaction(
        connection=connection,
        provider_call_id=provider_call_id,
        event_type="interaction.initiated",
        causation_id=causation_id,
        channel=channel,
        direction=Interaction.Direction.INBOUND,
        status=Interaction.Status.INITIATED,
        from_number=from_number,
        to_number=to_number or connection.inbound_number,
    )


def mark_session_ended(session: VoiceSession, *, ended_at: datetime) -> None:
    """End a session the provider says is over, unless it already finished."""

    if session.status in {VoiceSession.Status.ENDED, VoiceSession.Status.FAILED}:
        return

    session.status = VoiceSession.Status.ENDED
    session.ended_at = ended_at
    session.save(update_fields=["status", "ended_at", "updated_at"])


def _find_or_create_interaction(
    *,
    connection: ChannelConnection,
    provider_call_id: str,
    event_type: str,
    causation_id: str,
    verify_tenancy: bool = False,
    **fields,
) -> tuple[Interaction, bool]:
    """One interaction per provider call, announced on the outbox when created."""

    existing = interaction_repository.filter_first(
        channel_connection=connection,
        provider_call_id=provider_call_id,
    )
    if existing is not None:
        return existing, False

    try:
        with transaction.atomic():
            interaction = interaction_repository.create(
                organisation=connection.organisation,
                contact_centre=connection.contact_centre,
                channel_connection=connection,
                provider_call_id=provider_call_id,
                **fields,
            )

            if verify_tenancy:
                assert_same_organisation(
                    organisation=connection.organisation,
                    objects=[
                        ("contact_centre", connection.contact_centre),
                        ("channel_connection", connection),
                    ],
                )

            write_outbox_event(
                organisation=connection.organisation,
                aggregate_type="interaction",
                aggregate_id=interaction.id,
                event_type=event_type,
                payload={
                    "channel": interaction.channel,
                    "direction": interaction.direction,
                    "provider_call_id": provider_call_id,
                },
                correlation_id=interaction.correlation_id,
                causation_id=causation_id,
            )

            return interaction, True
    except IntegrityError:
        # A concurrent webhook created the interaction first. Re-read it.
        return (
            interaction_repository.get(
                channel_connection=connection,
                provider_call_id=provider_call_id,
            ),
            False,
        )

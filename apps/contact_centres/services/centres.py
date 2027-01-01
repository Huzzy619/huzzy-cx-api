"""Contact-centre configuration."""

from typing import Any
from uuid import UUID

from django.core.exceptions import ObjectDoesNotExist
from django.db import IntegrityError
from django.http import Http404

from apps.common.base_service import BaseService
from apps.common.exceptions import ValidationError
from apps.common.tenancy import assert_same_organisation
from apps.contact_centres.models import ChannelConnection, ContactCentre, Queue
from apps.contact_centres.repositories import (
    channel_connection_repository,
    contact_centre_repository,
    queue_repository,
)
from apps.organisations.repositories import organisation_repository


async def _organisation(organisation_id):
    try:
        return await organisation_repository.aget(pk=organisation_id)
    except ObjectDoesNotExist as exc:
        raise Http404 from exc


async def _centre(organisation_id, centre_id: UUID) -> ContactCentre:
    centre = await contact_centre_repository.in_organisation(
        organisation_id=organisation_id, centre_id=centre_id
    )
    if centre is None:
        raise Http404

    return centre


def create_contact_centre(*, organisation, name: str, timezone: str) -> ContactCentre:
    """Sync helper for nesting inside another ``@atomic_core`` (registration)."""

    try:
        return contact_centre_repository.create(
            organisation=organisation,
            name=name,
            timezone=timezone or "Africa/Lagos",
        )
    except IntegrityError as exc:
        raise ValidationError(
            "A contact centre with that name already exists."
        ) from exc


async def acreate_contact_centre(
    *, organisation, name: str, timezone: str
) -> ContactCentre:
    try:
        return await contact_centre_repository.acreate(
            organisation=organisation,
            name=name,
            timezone=timezone or "Africa/Lagos",
        )
    except IntegrityError as exc:
        raise ValidationError(
            "A contact centre with that name already exists."
        ) from exc


def create_queue(
    *,
    organisation,
    contact_centre: ContactCentre,
    name: str,
    routing_strategy: str,
    max_wait_seconds: int,
) -> Queue:
    """Sync helper for nesting inside another ``@atomic_core`` (registration)."""

    assert_same_organisation(
        organisation=organisation,
        objects=[("contact_centre", contact_centre)],
    )
    allowed = {choice for choice, _ in Queue.RoutingStrategy.choices}
    if routing_strategy not in allowed:
        raise ValidationError("Unknown routing strategy.")

    try:
        return queue_repository.create(
            organisation=organisation,
            contact_centre=contact_centre,
            name=name,
            routing_strategy=routing_strategy,
            max_wait_seconds=max_wait_seconds,
        )
    except IntegrityError as exc:
        raise ValidationError("A queue with that name already exists.") from exc


async def acreate_queue(
    *,
    organisation,
    contact_centre: ContactCentre,
    name: str,
    routing_strategy: str,
    max_wait_seconds: int,
) -> Queue:
    assert_same_organisation(
        organisation=organisation,
        objects=[("contact_centre", contact_centre)],
    )
    allowed = {choice for choice, _ in Queue.RoutingStrategy.choices}
    if routing_strategy not in allowed:
        raise ValidationError("Unknown routing strategy.")

    try:
        return await queue_repository.acreate(
            organisation=organisation,
            contact_centre=contact_centre,
            name=name,
            routing_strategy=routing_strategy,
            max_wait_seconds=max_wait_seconds,
        )
    except IntegrityError as exc:
        raise ValidationError("A queue with that name already exists.") from exc


async def create_channel_connection(
    *,
    organisation,
    contact_centre: ContactCentre,
    channel: str,
    provider: str,
    provider_account_id: str,
    inbound_number: str,
    credential_reference: str,
) -> ChannelConnection:
    assert_same_organisation(
        organisation=organisation,
        objects=[("contact_centre", contact_centre)],
    )

    if channel != ChannelConnection.Channel.VOICE:
        raise ValidationError("Only the voice channel is available in this release.")

    try:
        return await channel_connection_repository.acreate(
            organisation=organisation,
            contact_centre=contact_centre,
            channel=channel,
            provider=provider,
            provider_account_id=provider_account_id,
            inbound_number=inbound_number,
            credential_reference=credential_reference,
        )
    except IntegrityError as exc:
        raise ValidationError(
            "That provider inbound number is already connected."
        ) from exc


class ListContactCentresService(BaseService):
    def __init__(self, organisation_id):
        self.organisation_id = organisation_id

    async def process(self, *args: Any, **kwargs: Any) -> list[ContactCentre]:
        return await contact_centre_repository.for_organisation(self.organisation_id)


class GetContactCentreService(BaseService):
    def __init__(self, organisation_id, centre_id: UUID):
        self.organisation_id = organisation_id
        self.centre_id = centre_id

    async def process(self, *args: Any, **kwargs: Any) -> ContactCentre:
        return await _centre(self.organisation_id, self.centre_id)


class CreateContactCentreService(BaseService):
    def __init__(self, organisation_id, *, name: str, timezone: str):
        self.organisation_id = organisation_id
        self.name = name
        self.timezone = timezone

    async def process(self, *args: Any, **kwargs: Any) -> ContactCentre:
        return await acreate_contact_centre(
            organisation=await _organisation(self.organisation_id),
            name=self.name,
            timezone=self.timezone,
        )


class ListQueuesService(BaseService):
    def __init__(self, organisation_id, centre_id: UUID):
        self.organisation_id = organisation_id
        self.centre_id = centre_id

    async def process(self, *args: Any, **kwargs: Any) -> list[Queue]:
        centre = await _centre(self.organisation_id, self.centre_id)
        return await queue_repository.for_centre(centre)


class CreateQueueService(BaseService):
    def __init__(self, organisation_id, centre_id: UUID, **fields: Any):
        self.organisation_id = organisation_id
        self.centre_id = centre_id
        self.fields = fields

    async def process(self, *args: Any, **kwargs: Any) -> Queue:
        centre = await _centre(self.organisation_id, self.centre_id)
        return await acreate_queue(
            organisation=centre.organisation,
            contact_centre=centre,
            **self.fields,
        )


class ListChannelsService(BaseService):
    def __init__(self, organisation_id, centre_id: UUID):
        self.organisation_id = organisation_id
        self.centre_id = centre_id

    async def process(self, *args: Any, **kwargs: Any) -> list[ChannelConnection]:
        centre = await _centre(self.organisation_id, self.centre_id)
        return await channel_connection_repository.for_centre(centre)


class ListVoiceChannelsService(BaseService):
    def __init__(self, organisation_id):
        self.organisation_id = organisation_id

    async def process(self, *args: Any, **kwargs: Any) -> list[ChannelConnection]:
        return await channel_connection_repository.voice_channels(self.organisation_id)


class CreateChannelService(BaseService):
    def __init__(self, organisation_id, centre_id: UUID, **fields: Any):
        self.organisation_id = organisation_id
        self.centre_id = centre_id
        self.fields = fields

    async def process(self, *args: Any, **kwargs: Any) -> ChannelConnection:
        centre = await _centre(self.organisation_id, self.centre_id)
        return await create_channel_connection(
            organisation=centre.organisation,
            contact_centre=centre,
            **self.fields,
        )

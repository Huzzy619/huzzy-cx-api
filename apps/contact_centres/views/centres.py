"""Contact centre, queue, and channel routes."""

from __future__ import annotations

from uuid import UUID

from ninja import Router
from ninja.errors import HttpError
from ninja.pagination import paginate

from apps.common.exceptions import KoraError
from apps.common.pagination import PageEnvelope
from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer
from apps.contact_centres.schemas import (
    ChannelConnectionCreate,
    ChannelConnectionRead,
    ContactCentreCreate,
    ContactCentreRead,
    QueueCreate,
    QueueRead,
)
from apps.contact_centres.services.centres import (
    CreateChannelService,
    CreateContactCentreService,
    CreateQueueService,
    GetContactCentreService,
    ListChannelsService,
    ListContactCentresService,
    ListQueuesService,
)

router = Router(tags=["contact-centres"], auth=UniversalAuthBearer())


def _http(exc: KoraError) -> HttpError:
    return HttpError(exc.http_status, exc.message)


@router.get("", response=list[ContactCentreRead])
@paginate(PageEnvelope)
async def list_contact_centres(request):
    request.auth.require(Permission.ROUTING_READ)
    return await ListContactCentresService(request.auth.organisation_id).process()


@router.post("", response={201: ContactCentreRead})
async def post_contact_centre(request, payload: ContactCentreCreate):
    request.auth.require(Permission.ROUTING_MANAGE)
    try:
        centre = await CreateContactCentreService(
            request.auth.organisation_id,
            name=payload.name,
            timezone=payload.timezone,
        ).process()
    except KoraError as exc:
        raise _http(exc) from exc
    return 201, centre


@router.get("/{centre_id}", response=ContactCentreRead)
async def get_contact_centre(request, centre_id: UUID):
    request.auth.require(Permission.ROUTING_READ)
    return await GetContactCentreService(
        request.auth.organisation_id, centre_id
    ).process()


@router.get("/{centre_id}/queues", response=list[QueueRead])
@paginate(PageEnvelope)
async def list_queues(request, centre_id: str):
    request.auth.require(Permission.ROUTING_READ)
    return await ListQueuesService(request.auth.organisation_id, centre_id).process()


@router.post("/{centre_id}/queues", response={201: QueueRead})
async def post_queue(request, centre_id: UUID, payload: QueueCreate):
    request.auth.require(Permission.ROUTING_MANAGE)
    try:
        queue = await CreateQueueService(
            request.auth.organisation_id,
            centre_id,
            name=payload.name,
            routing_strategy=payload.routing_strategy,
            max_wait_seconds=payload.max_wait_seconds,
        ).process()
    except KoraError as exc:
        raise _http(exc) from exc
    return 201, queue


@router.get("/{centre_id}/channels", response=list[ChannelConnectionRead])
@paginate(PageEnvelope)
async def list_channels(request, centre_id: str):
    request.auth.require(Permission.ROUTING_READ)
    return await ListChannelsService(request.auth.organisation_id, centre_id).process()


@router.post("/{centre_id}/channels", response={201: ChannelConnectionRead})
async def post_channel(request, centre_id: UUID, payload: ChannelConnectionCreate):
    request.auth.require(Permission.ROUTING_MANAGE)
    try:
        connection = await CreateChannelService(
            request.auth.organisation_id,
            centre_id,
            channel=payload.channel,
            provider=payload.provider,
            provider_account_id=payload.provider_account_id,
            inbound_number=payload.inbound_number,
            credential_reference=payload.credential_reference,
        ).process()
    except KoraError as exc:
        raise _http(exc) from exc
    return 201, connection

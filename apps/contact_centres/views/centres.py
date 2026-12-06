"""Contact centre, queue, and channel routes."""

from uuid import UUID

from ninja import Router
from ninja.errors import HttpError
from ninja.pagination import paginate

from apps.common.exceptions import KoraError
from apps.common.pagination import PageEnvelope
from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer, require_permission
from apps.contact_centres.cache import (
    centre_channels_cache,
    contact_centre_cache,
    contact_centres_cache,
    queues_cache,
)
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
@require_permission(Permission.ROUTING_READ)
async def list_contact_centres(request):
    org_id = request.auth.organisation_id
    return await contact_centres_cache.aget_or_build(
        lambda: ListContactCentresService(org_id).process(), scope_id=org_id
    )


@router.post("", response={201: ContactCentreRead})
@require_permission(Permission.ROUTING_MANAGE)
async def post_contact_centre(request, payload: ContactCentreCreate):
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
@require_permission(Permission.ROUTING_READ)
async def get_contact_centre(request, centre_id: UUID):
    org_id = request.auth.organisation_id
    return await contact_centre_cache.aget_or_build(
        lambda: GetContactCentreService(org_id, centre_id).process(),
        centre_id,
        scope_id=org_id,
    )


@router.get("/{centre_id}/queues", response=list[QueueRead])
@paginate(PageEnvelope)
@require_permission(Permission.ROUTING_READ)
async def list_queues(request, centre_id: str):
    org_id = request.auth.organisation_id
    return await queues_cache.aget_or_build(
        lambda: ListQueuesService(org_id, UUID(centre_id)).process(),
        centre_id,
        scope_id=org_id,
    )


@router.post("/{centre_id}/queues", response={201: QueueRead})
@require_permission(Permission.ROUTING_MANAGE)
async def post_queue(request, centre_id: UUID, payload: QueueCreate):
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
@require_permission(Permission.ROUTING_READ)
async def list_channels(request, centre_id: str):
    org_id = request.auth.organisation_id
    return await centre_channels_cache.aget_or_build(
        lambda: ListChannelsService(org_id, UUID(centre_id)).process(),
        centre_id,
        scope_id=org_id,
    )


@router.post("/{centre_id}/channels", response={201: ChannelConnectionRead})
@require_permission(Permission.ROUTING_MANAGE)
async def post_channel(request, centre_id: UUID, payload: ChannelConnectionCreate):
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

"""The workspace's voice channels, for choosing where a callback calls from."""

from ninja import Router
from ninja.pagination import paginate

from apps.common.pagination import PageEnvelope
from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer, require_permission
from apps.contact_centres.schemas import VoiceChannelRead
from apps.contact_centres.services.centres import ListVoiceChannelsService

router = Router(tags=["contact-centres"], auth=UniversalAuthBearer())


@router.get("", response=list[VoiceChannelRead])
@paginate(PageEnvelope)
@require_permission(Permission.CALLBACKS_READ)
async def list_voice_channels(request):
    """Every voice channel in the organisation, across contact centres.

    A callback needs one of these ids.

    Used by: the public API, with an API key. No app screen.
    """

    return await ListVoiceChannelsService(request.auth.organisation_id).process()

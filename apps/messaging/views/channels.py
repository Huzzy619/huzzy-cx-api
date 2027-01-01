"""Org-scoped messaging channel management."""

from uuid import UUID

from ninja import Router
from ninja.pagination import paginate

from apps.common.exceptions import KoraError
from apps.common.http import kora_http
from apps.common.pagination import PageEnvelope
from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer, require_permission
from apps.messaging.cache import messaging_channels_cache
from apps.messaging.schemas import (
    GenericConnectRequest,
    MessageRead,
    MessageTemplateCreate,
    MessageTemplateRead,
    MessagingChannelOrchestrationPatch,
    MessagingChannelRead,
    MetaConnectRequest,
)
from apps.messaging.services import connect
from apps.messaging.services.conversation.messages import ListInteractionMessagesService

router = Router(tags=["messaging"], auth=UniversalAuthBearer())


@router.get("/channels", response=list[MessagingChannelRead])
@paginate(PageEnvelope)
@require_permission(Permission.ROUTING_READ)
async def list_channels(request):
    """The organisation's messaging channels.

    Used by: web Settings > Messaging, Settings and Overview.
    """

    org_id = request.auth.organisation_id
    return await messaging_channels_cache.aget_or_build(
        lambda: connect.list_channels(organisation_id=org_id), scope_id=org_id
    )


@router.post("/channels/connect/meta", response={201: MessagingChannelRead})
@require_permission(Permission.ROUTING_MANAGE)
async def connect_meta(request, payload: MetaConnectRequest):
    """Connect a WhatsApp number for messages through Meta.

    Used by: web Settings > Messaging.
    """

    try:
        row = await connect.connect_channel(
            organisation_id=request.auth.organisation_id,
            contact_centre_id=payload.contact_centre_id,
            provider_type="meta_cloud",
            name=payload.name,
            phone_number_id=payload.phone_number_id,
            access_token=payload.access_token,
            waba_id=payload.waba_id,
            display_address=payload.display_address,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc

    return 201, row


@router.post("/channels/connect/generic", response={201: MessagingChannelRead})
@require_permission(Permission.ROUTING_MANAGE)
async def connect_generic(request, payload: GenericConnectRequest):
    """Connect any other messaging provider by webhook.

    Used by: web Settings > Messaging.
    """

    try:
        row = await connect.connect_channel(
            organisation_id=request.auth.organisation_id,
            contact_centre_id=payload.contact_centre_id,
            provider_type="generic_webhook",
            name=payload.name,
            access_token=payload.access_token,
            outbound_url=payload.outbound_url,
            signing_secret=payload.signing_secret,
            verify_token=payload.verify_token,
            outbound_auth_header=payload.outbound_auth_header,
            inbound_path_map=payload.inbound_path_map or {},
        )
    except KoraError as exc:
        raise kora_http(exc) from exc

    return 201, row


@router.post("/channels/{channel_id}/disable", response=MessagingChannelRead)
@require_permission(Permission.ROUTING_MANAGE)
async def disable_channel(request, channel_id: UUID):
    """Turn off a messaging channel, so it stops sending and receiving.

    Used by: web Settings > Messaging.
    """

    try:
        row = await connect.disable_channel(
            organisation_id=request.auth.organisation_id,
            channel_id=channel_id,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc

    return row


@router.patch("/channels/{channel_id}/orchestration", response=MessagingChannelRead)
@require_permission(Permission.ROUTING_MANAGE)
async def patch_channel_orchestration(
    request, channel_id: UUID, payload: MessagingChannelOrchestrationPatch
):
    """Choose what answers this channel: a workflow or an agent.

    Used by: web Settings > Messaging.
    """

    from apps.workflows.services.binding.binds import patch_messaging_channel

    try:
        row = await patch_messaging_channel(
            organisation_id=request.auth.organisation_id,
            channel_id=channel_id,
            workflow_definition_id=payload.workflow_definition_id,
            clear_workflow=payload.clear_workflow,
            voice_agent_id=payload.voice_agent_id,
            clear_agent=payload.clear_agent,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc

    return await connect.channel_payload(row)


@router.get(
    "/channels/{channel_id}/templates",
    response=list[MessageTemplateRead],
)
@require_permission(Permission.ROUTING_READ)
async def list_templates(request, channel_id: UUID):
    """A channel's message templates.

    Used by: no app screen yet.
    """

    try:
        return await connect.list_templates(
            organisation_id=request.auth.organisation_id,
            channel_id=channel_id,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc


@router.post(
    "/channels/{channel_id}/templates",
    response={201: MessageTemplateRead},
)
@require_permission(Permission.ROUTING_MANAGE)
async def create_template(request, channel_id: UUID, payload: MessageTemplateCreate):
    """Add a message template to a channel.

    Used by: no app screen yet.
    """

    try:
        row = await connect.create_template(
            organisation_id=request.auth.organisation_id,
            channel_id=channel_id,
            name=payload.name,
            locale=payload.locale,
            components=payload.components,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc

    return 201, row


@router.get(
    "/interactions/{interaction_id}/messages",
    response=list[MessageRead],
)
@paginate(PageEnvelope)
@require_permission(Permission.ROUTING_READ)
async def list_messages(request, interaction_id: UUID):
    """The messages in a conversation.

    The apps read ``/interactions/{id}/conversation`` instead.

    Used by: no app calls it now.
    """

    return await ListInteractionMessagesService(
        organisation_id=request.auth.organisation_id,
        interaction_id=interaction_id,
    ).process()

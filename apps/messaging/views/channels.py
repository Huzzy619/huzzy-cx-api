"""Org-scoped messaging channel management."""

from uuid import UUID

from ninja import Router
from ninja.errors import HttpError
from ninja.pagination import paginate

from apps.common.exceptions import KoraError, ValidationError
from apps.common.pagination import PageEnvelope
from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer, require_permission
from apps.messaging.models import Message
from apps.messaging.registry import assert_connectable
from apps.messaging.schemas import (
    GenericConnectRequest,
    MessageRead,
    MessageTemplateCreate,
    MessageTemplateRead,
    MessagingChannelOrchestrationPatch,
    MessagingChannelRead,
    MetaConnectRequest,
    StubConnectRequest,
)
from apps.messaging.services import connect

router = Router(tags=["messaging"], auth=UniversalAuthBearer())


def _http(exc: KoraError) -> HttpError:
    return HttpError(exc.http_status, exc.message)


@router.get("/channels", response=list[MessagingChannelRead])
@paginate(PageEnvelope)
@require_permission(Permission.ROUTING_READ)
async def list_channels(request):
    return await connect.list_channels(organisation_id=request.auth.organisation_id)


@router.post("/channels/connect/meta", response={201: MessagingChannelRead})
@require_permission(Permission.ROUTING_MANAGE)
async def connect_meta(request, payload: MetaConnectRequest):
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
        raise _http(exc) from exc
    return 201, row


@router.post("/channels/connect/generic", response={201: MessagingChannelRead})
@require_permission(Permission.ROUTING_MANAGE)
async def connect_generic(request, payload: GenericConnectRequest):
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
        raise _http(exc) from exc
    return 201, row


@router.post("/channels/connect", response={201: MessagingChannelRead})
@require_permission(Permission.ROUTING_MANAGE)
async def connect_stub_or_dispatch(request, payload: StubConnectRequest):
    """Unified connect entry — stubs return coming soon."""
    try:
        assert_connectable(payload.provider_type)
        raise ValidationError(
            "Use /channels/connect/meta or /channels/connect/generic."
        )
    except KoraError as exc:
        raise _http(exc) from exc


@router.post("/channels/{channel_id}/disable", response=MessagingChannelRead)
@require_permission(Permission.ROUTING_MANAGE)
async def disable_channel(request, channel_id: UUID):
    try:
        row = await connect.disable_channel(
            organisation_id=request.auth.organisation_id,
            channel_id=channel_id,
        )
    except KoraError as exc:
        raise _http(exc) from exc
    return row


@router.patch("/channels/{channel_id}/orchestration", response=MessagingChannelRead)
@require_permission(Permission.ROUTING_MANAGE)
async def patch_channel_orchestration(
    request, channel_id: UUID, payload: MessagingChannelOrchestrationPatch
):
    """Optional workflow bind. Clear to keep DigitalAgentWorkflow simple path."""
    from apps.workflows.services.binds import patch_messaging_channel

    try:
        row = await patch_messaging_channel(
            organisation_id=request.auth.organisation_id,
            channel_id=channel_id,
            workflow_definition_id=payload.workflow_definition_id,
            clear_workflow=payload.clear_workflow,
        )
    except KoraError as exc:
        raise _http(exc) from exc
    return connect._payload(row)


@router.get(
    "/channels/{channel_id}/templates",
    response=list[MessageTemplateRead],
)
@require_permission(Permission.ROUTING_READ)
async def list_templates(request, channel_id: UUID):
    try:
        return await connect.list_templates(
            organisation_id=request.auth.organisation_id,
            channel_id=channel_id,
        )
    except KoraError as exc:
        raise _http(exc) from exc


@router.post(
    "/channels/{channel_id}/templates",
    response={201: MessageTemplateRead},
)
@require_permission(Permission.ROUTING_MANAGE)
async def create_template(request, channel_id: UUID, payload: MessageTemplateCreate):
    try:
        row = await connect.create_template(
            organisation_id=request.auth.organisation_id,
            channel_id=channel_id,
            name=payload.name,
            locale=payload.locale,
            components=payload.components,
        )
    except KoraError as exc:
        raise _http(exc) from exc
    return 201, row


@router.get(
    "/interactions/{interaction_id}/messages",
    response=list[MessageRead],
)
@paginate(PageEnvelope)
@require_permission(Permission.ROUTING_READ)
async def list_messages(request, interaction_id: UUID):

    rows = Message.objects.filter(
        organisation_id=request.auth.organisation_id,
        interaction_id=interaction_id,
    ).order_by("created_at")
    return [
        {
            "id": r.id,
            "interaction_id": r.interaction_id,
            "direction": r.direction,
            "body": r.body,
            "status": r.status,
            "provider_message_id": r.provider_message_id,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        async for r in rows
    ]

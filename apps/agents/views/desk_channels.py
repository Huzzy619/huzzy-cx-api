"""Desk channel parity and density (S21).

GET  /interactions/{id}/conversation   thread + 24h window + templates
POST /interactions/{id}/messages       agent reply (free-form or template)
GET  /me/preferences                   density
PUT  /me/preferences
"""

from uuid import UUID

from django.http import HttpResponse
from ninja import Router
from ninja.files import UploadedFile

from apps.agents.schemas import (
    AttachmentUploadOut,
    AttachmentUrlOut,
    DeskConversationOut,
    DeskMessageInput,
    DeskSendOut,
    PreferenceInput,
)
from apps.agents.services.desk_messaging import (
    attachment_url,
    conversation_for_desk,
    send_from_desk,
)
from apps.agents.services.desk_preferences import (
    GetDeskPreferencesService,
    UpdateDeskPreferencesService,
    UploadDeskAttachmentService,
)
from apps.common.exceptions import KoraError
from apps.common.http import kora_http
from apps.common.security import UniversalAuthBearer

# Signed-in people only: these routes check who the person is, not a scope.
router = Router(tags=["desk"], auth=UniversalAuthBearer(allow_api_keys=False))


@router.get(
    "/interactions/{interaction_id}/conversation", response={200: DeskConversationOut}
)
async def get_conversation(request, interaction_id: UUID):
    """The messages in a conversation, for the person handling it.

    Used by: web Omnichannel; mobile conversation thread.
    """

    try:
        return await conversation_for_desk(
            organisation_id=request.auth.organisation_id, interaction_id=interaction_id
        )
    except KoraError as exc:
        raise kora_http(exc) from exc


@router.post("/interactions/{interaction_id}/messages", response={200: DeskSendOut})
async def post_message(request, interaction_id: UUID, payload: DeskMessageInput):
    """Send the customer a message or approved template, with an uploaded file if there
    is one. The idempotency key stops a retry sending it twice.

    Used by: web Omnichannel, message box; mobile conversation thread.
    """

    try:
        return await send_from_desk(
            organisation_id=request.auth.organisation_id,
            interaction_id=interaction_id,
            body=payload.body,
            template_name=payload.template_name,
            idempotency_key=payload.idempotency_key,
            upload_id=payload.upload_id,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc


@router.post(
    "/interactions/{interaction_id}/attachments", response={201: AttachmentUploadOut}
)
async def post_attachment(request, interaction_id: UUID, file: UploadedFile):
    """Upload a photo (JPEG/PNG, 5 MB) or PDF (16 MB) to send in this conversation.

    Used by: mobile conversation thread.
    """

    try:
        upload = await UploadDeskAttachmentService(
            organisation_id=request.auth.organisation_id,
            interaction_id=interaction_id,
            user_id=request.auth.user_id,
            size=file.size,
            read_content=file.read,
            filename=file.name or "",
        ).process()
    except KoraError as exc:
        raise kora_http(exc) from exc

    return 201, upload


@router.get(
    "/interactions/{interaction_id}/attachments/{asset_id}",
    response={200: AttachmentUrlOut},
)
async def get_attachment(
    request, interaction_id: UUID, asset_id: UUID, response: HttpResponse
):
    """A 5-minute link to one attachment; never cached.

    Used by: mobile conversation thread.
    """

    try:
        result = await attachment_url(
            organisation_id=request.auth.organisation_id,
            interaction_id=interaction_id,
            asset_id=asset_id,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc

    response["Cache-Control"] = "no-store"
    return result


@router.get("/me/preferences", response={200: dict})
async def get_preferences(request):
    """How the person likes their desk laid out.

    Used by: web Profile and Omnichannel.
    """

    return await GetDeskPreferencesService(user_id=request.auth.user_id).process()


@router.put("/me/preferences", response={200: dict})
async def put_preferences(request, payload: PreferenceInput):
    """Save how the person likes their desk laid out.

    Used by: web Profile and Omnichannel.
    """

    return await UpdateDeskPreferencesService(
        user_id=request.auth.user_id, density=payload.density
    ).process()

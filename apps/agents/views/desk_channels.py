"""Desk channel parity and density (S21).

GET  /interactions/{id}/conversation   thread + 24h window + templates
POST /interactions/{id}/messages       agent reply (free-form or template)
GET  /me/preferences                   density
PUT  /me/preferences
"""

from typing import Literal
from uuid import UUID

from django.http import HttpResponse
from ninja import Router, Schema
from ninja.files import UploadedFile

from apps.agents.models import DeskPreference
from apps.agents.schemas import (
    AttachmentUploadOut,
    DeskConversationOut,
    DeskSendOut,
)
from apps.agents.services.desk_messaging import (
    attachment_url,
    conversation_for_desk,
    send_from_desk,
)
from apps.common.exceptions import KoraError
from apps.common.http import kora_http
from apps.common.security import UniversalAuthBearer
from apps.messaging.services.desk_uploads import LIMITS, create_upload

router = Router(tags=["desk"], auth=UniversalAuthBearer())

CHANNEL_DEFAULTS = {"whatsapp": "compact", "voice": "comfortable"}


class DeskMessageInput(Schema):
    body: str = ""
    template_name: str | None = None
    idempotency_key: str = ""
    # From POST .../attachments; ``body`` becomes the caption.
    upload_id: str | None = None


class AttachmentUrlOut(Schema):
    url: str
    mime_type: str
    expires_in: int


class PreferenceInput(Schema):
    density: Literal["comfortable", "compact"] | None = None


@router.get(
    "/interactions/{interaction_id}/conversation", response={200: DeskConversationOut}
)
async def get_conversation(request, interaction_id: UUID):
    try:
        return await conversation_for_desk(
            organisation_id=request.auth.organisation_id, interaction_id=interaction_id
        )
    except KoraError as exc:
        raise kora_http(exc) from exc


@router.post("/interactions/{interaction_id}/messages", response={200: DeskSendOut})
async def post_message(request, interaction_id: UUID, payload: DeskMessageInput):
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
    """Upload a photo (JPEG/PNG, 5 MB) or PDF (16 MB) to send in this conversation."""

    from apps.agents.services.desk_messaging import _interaction
    from apps.common.exceptions import ValidationError

    try:
        await _interaction(request.auth.organisation_id, interaction_id)
        if (file.size or 0) > max(LIMITS.values()):
            raise ValidationError("That file is too large.")
        upload = await create_upload(
            organisation_id=request.auth.organisation_id,
            interaction_id=interaction_id,
            user_id=request.auth.user_id,
            content=file.read(),
            filename=file.name or "",
        )
    except KoraError as exc:
        raise kora_http(exc) from exc
    return 201, {
        "upload_id": upload.upload_id,
        "kind": upload.kind,
        "mime_type": upload.mime_type,
        "size_bytes": upload.size_bytes,
        "filename": upload.filename,
    }


@router.get(
    "/interactions/{interaction_id}/attachments/{asset_id}",
    response={200: AttachmentUrlOut},
)
async def get_attachment(
    request, interaction_id: UUID, asset_id: UUID, response: HttpResponse
):
    """A 5-minute link to one attachment; never cached."""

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


def _prefs(row: DeskPreference | None) -> dict:
    return {
        "density": (row.density or None) if row else None,
        "channel_defaults": CHANNEL_DEFAULTS,
    }


@router.get("/me/preferences", response={200: dict})
async def get_preferences(request):
    row = await DeskPreference.objects.filter(user_id=request.auth.user_id).afirst()
    return _prefs(row)


@router.put("/me/preferences", response={200: dict})
async def put_preferences(request, payload: PreferenceInput):
    row, _ = await DeskPreference.objects.aupdate_or_create(
        user_id=request.auth.user_id, defaults={"density": payload.density or ""}
    )
    return _prefs(row)

"""Desk channel parity and density (S21).

GET  /interactions/{id}/conversation   thread + 24h window + templates
POST /interactions/{id}/messages       agent reply (free-form or template)
GET  /me/preferences                   density
PUT  /me/preferences
"""

from typing import Literal
from uuid import UUID

from ninja import Router, Schema

from apps.agents.models import DeskPreference
from apps.agents.services.desk_messaging import conversation_for_desk, send_from_desk
from apps.common.exceptions import KoraError
from apps.common.http import kora_http
from apps.common.security import UniversalAuthBearer

router = Router(tags=["desk"], auth=UniversalAuthBearer())

CHANNEL_DEFAULTS = {"whatsapp": "compact", "voice": "comfortable"}


class DeskMessageInput(Schema):
    body: str = ""
    template_name: str | None = None
    idempotency_key: str = ""


class PreferenceInput(Schema):
    density: Literal["comfortable", "compact"] | None = None


@router.get("/interactions/{interaction_id}/conversation", response={200: dict})
async def get_conversation(request, interaction_id: UUID):
    try:
        return await conversation_for_desk(
            organisation_id=request.auth.organisation_id, interaction_id=interaction_id
        )
    except KoraError as exc:
        raise kora_http(exc) from exc


@router.post("/interactions/{interaction_id}/messages", response={200: dict})
async def post_message(request, interaction_id: UUID, payload: DeskMessageInput):
    try:
        return await send_from_desk(
            organisation_id=request.auth.organisation_id,
            interaction_id=interaction_id,
            body=payload.body,
            template_name=payload.template_name,
            idempotency_key=payload.idempotency_key,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc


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

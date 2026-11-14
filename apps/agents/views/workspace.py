"""Escalation desk HTTP API.

Offer rings and wrap-up stay on these routes. Personal toasts and offline
SMS and email belong to the notifications app.
"""

from __future__ import annotations

from uuid import UUID

from ninja import Router, Schema
from ninja.errors import HttpError
from ninja.pagination import paginate

from apps.agents.presence import touch_presence
from apps.common.exceptions import KoraError, PermissionDeniedError
from apps.common.pagination import PageEnvelope
from apps.common.security import UniversalAuthBearer
from apps.routing.services.desk import (
    accept_offer,
    agent_for_principal,
    list_offers,
    listen_to_interaction,
    reject_offer,
    screen_pop_for,
    wrap_up_interaction,
)

router = Router(tags=["workspace"], auth=UniversalAuthBearer())


class PresenceInput(Schema):
    ttl_seconds: int = 30


class RejectInput(Schema):
    reason: str = ""


class WrapUpInput(Schema):
    code: str
    notes: str = ""


def _http(exc: KoraError) -> HttpError:
    return HttpError(exc.http_status, exc.message)


def _ids(request) -> tuple[str, str]:
    return str(request.auth.organisation_id), str(request.auth.user_id)


@router.post("/presence", response={200: dict})
async def renew_presence(request, payload: PresenceInput):
    organisation_id, user_id = _ids(request)
    try:
        agent = await agent_for_principal(
            organisation_id=organisation_id, user_id=user_id
        )
        await touch_presence(
            organisation_id=organisation_id,
            agent_id=agent.id,
            ttl_seconds=payload.ttl_seconds,
        )
    except KoraError as exc:
        raise _http(exc) from exc
    return {"status": "renewed", "agent_id": str(agent.id)}


@router.get("/offers", response=list[dict])
@paginate(PageEnvelope)
async def list_workspace_offers(request):
    organisation_id, user_id = _ids(request)
    return await list_offers(organisation_id=organisation_id, user_id=user_id)


@router.post("/offers/{assignment_id}/accept", response={200: dict})
async def accept_workspace_offer(request, assignment_id: UUID):
    organisation_id, user_id = _ids(request)
    try:
        agent = await agent_for_principal(
            organisation_id=organisation_id, user_id=user_id
        )
        result = await accept_offer(assignment_id=assignment_id, agent=agent)
    except KoraError as exc:
        raise _http(exc) from exc
    return {
        "assignment_id": str(result["assignment_id"]),
        "interaction_id": str(result["interaction_id"]),
        "room_name": result["room_name"],
        "token": result["token"],
        "livekit_url": result["livekit_url"],
        "can_publish": True,
    }


@router.post("/offers/{assignment_id}/reject", response={200: dict})
async def reject_workspace_offer(request, assignment_id: UUID, payload: RejectInput):
    organisation_id, user_id = _ids(request)
    try:
        agent = await agent_for_principal(
            organisation_id=organisation_id, user_id=user_id
        )
        result = await reject_offer(
            assignment_id=assignment_id, agent=agent, reason=payload.reason
        )
    except KoraError as exc:
        raise _http(exc) from exc
    return {
        "assignment_id": str(result["assignment_id"]),
        "status": result["status"],
    }


@router.get("/interactions/{interaction_id}/screen-pop", response={200: dict})
async def get_screen_pop(request, interaction_id: UUID):
    organisation_id, _user_id = _ids(request)
    try:
        return await screen_pop_for(
            organisation_id=organisation_id, interaction_id=interaction_id
        )
    except KoraError as exc:
        raise _http(exc) from exc


@router.post("/interactions/{interaction_id}/wrap-up", response={200: dict})
async def post_wrap_up(request, interaction_id: UUID, payload: WrapUpInput):
    organisation_id, _user_id = _ids(request)
    try:
        interaction = await wrap_up_interaction(
            organisation_id=organisation_id,
            interaction_id=interaction_id,
            code=payload.code,
            notes=payload.notes,
        )
    except KoraError as exc:
        raise _http(exc) from exc
    return {"interaction_id": str(interaction.id), "status": interaction.status}


@router.post("/interactions/{interaction_id}/listen", response={200: dict})
async def post_listen(request, interaction_id: UUID):
    if request.auth.role != "supervisor":
        raise _http(PermissionDeniedError("Only a supervisor can listen."))
    organisation_id, user_id = _ids(request)
    try:
        return await listen_to_interaction(
            organisation_id=organisation_id,
            user_id=user_id,
            interaction_id=interaction_id,
        )
    except KoraError as exc:
        raise _http(exc) from exc

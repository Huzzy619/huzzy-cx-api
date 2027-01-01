"""Escalation desk HTTP API.

Offer rings and wrap-up stay on these routes. Personal toasts and offline
SMS and email belong to the notifications app.
"""

from uuid import UUID

from ninja import Router
from ninja.pagination import paginate

from apps.agents.presence import touch_presence
from apps.agents.schemas import (
    AcceptOut,
    DispositionOut,
    FloorOut,
    OfferOut,
    PresenceInput,
    RejectInput,
    RejectOut,
    ScreenPopOut,
    WrapUpInput,
    WrapUpOut,
)
from apps.agents.utils import principal_ids
from apps.common.exceptions import KoraError, PermissionDeniedError
from apps.common.http import kora_http
from apps.common.pagination import PageEnvelope
from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer, require_permission
from apps.routing.dispositions import DISPOSITIONS
from apps.routing.services.desk import (
    accept_offer,
    agent_for_principal,
    list_offers,
    listen_to_interaction,
    reject_offer,
    screen_pop_for,
    wrap_up_interaction,
)

# Signed-in people only: these routes check who the person is, not a scope.
router = Router(tags=["workspace"], auth=UniversalAuthBearer(allow_api_keys=False))


@router.post("/presence", response={200: dict})
async def renew_presence(request, payload: PresenceInput):
    """Renew the person's availability for the desk and return its current state.

    Used by: web availability control in the header and Omnichannel.
    """

    organisation_id, user_id = principal_ids(request)

    try:
        agent = await agent_for_principal(
            organisation_id=organisation_id, user_id=user_id
        )

        from apps.agents.presence import PresenceStatus, get_presence
        from apps.agents.surfaces import record_surface

        if (
            await get_presence(organisation_id=organisation_id, agent_id=agent.id)
            is not PresenceStatus.OFFLINE
        ):
            await record_surface(
                organisation_id=organisation_id,
                agent_id=agent.id,
                device_session_id=request.auth.device_session_id,
            )

        await touch_presence(
            organisation_id=organisation_id,
            agent_id=agent.id,
            ttl_seconds=payload.ttl_seconds,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc

    return {"status": "renewed", "agent_id": str(agent.id)}


@router.get("/floor", response=FloorOut)
@require_permission(Permission.FLOOR_READ)
async def get_floor(request):
    """Live supervisor floor: queues, people and conversations (S19).

    Used by: web Floor (/app/supervisor); mobile Floor.
    """

    from apps.routing.services.floor import floor_snapshot

    return await floor_snapshot(organisation_id=request.auth.organisation_id)


@router.get("/dispositions", response=list[DispositionOut])
async def list_dispositions(request):
    """Wrap-up outcomes for this workspace (INT-71).

    Used by: web Omnichannel, Intervene and the call dock; mobile Wrap-up.
    """

    return DISPOSITIONS


@router.get("/offers", response=list[OfferOut])
@paginate(PageEnvelope)
async def list_workspace_offers(request):
    """Conversations waiting for this person to accept.

    Used by: web Omnichannel (/app/workspace/omnichannel); mobile Desk.
    """

    organisation_id, user_id = principal_ids(request)
    return await list_offers(organisation_id=organisation_id, user_id=user_id)


@router.post("/offers/{assignment_id}/accept", response={200: AcceptOut})
async def accept_workspace_offer(request, assignment_id: UUID):
    """Accept a conversation that was offered.

    For a call, this also returns how to join it.

    Used by: web Omnichannel; mobile Desk and the incoming call screen.
    """

    organisation_id, user_id = principal_ids(request)

    try:
        agent = await agent_for_principal(
            organisation_id=organisation_id, user_id=user_id
        )
        result = await accept_offer(
            assignment_id=assignment_id,
            agent=agent,
            device_session_id=request.auth.device_session_id,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc

    return {
        "assignment_id": str(result["assignment_id"]),
        "interaction_id": str(result["interaction_id"]),
        "room_name": result["room_name"],
        "token": result["token"],
        "media_url": result["media_url"],
        "can_publish": True,
        "assistant_removed": result["assistant_removed"],
    }


@router.post("/offers/{assignment_id}/reject", response={200: RejectOut})
async def reject_workspace_offer(request, assignment_id: UUID, payload: RejectInput):
    """Decline a conversation, so it goes to someone else.

    Used by: web Omnichannel; mobile Desk and the incoming call screen.
    """

    organisation_id, user_id = principal_ids(request)

    try:
        agent = await agent_for_principal(
            organisation_id=organisation_id, user_id=user_id
        )
        result = await reject_offer(
            assignment_id=assignment_id, agent=agent, reason=payload.reason
        )
    except KoraError as exc:
        raise kora_http(exc) from exc

    return {
        "assignment_id": str(result["assignment_id"]),
        "status": result["status"],
    }


@router.get("/interactions/{interaction_id}/screen-pop", response={200: ScreenPopOut})
async def get_screen_pop(request, interaction_id: UUID):
    """What a person should know as they pick up: the customer, the reason and the
    story so far.

    Used by: web Omnichannel and Intervene; mobile Desk.
    """

    organisation_id, _user_id = principal_ids(request)
    try:
        return await screen_pop_for(
            organisation_id=organisation_id, interaction_id=interaction_id
        )
    except KoraError as exc:
        raise kora_http(exc) from exc


@router.post("/interactions/{interaction_id}/wrap-up", response={200: WrapUpOut})
async def post_wrap_up(request, interaction_id: UUID, payload: WrapUpInput):
    """Save the outcome and notes, and finish the conversation.

    Used by: web Omnichannel and Intervene; mobile Wrap-up.
    """

    organisation_id, _user_id = principal_ids(request)

    try:
        interaction = await wrap_up_interaction(
            organisation_id=organisation_id,
            interaction_id=interaction_id,
            code=payload.code,
            notes=payload.notes,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc

    return {"interaction_id": str(interaction.id), "status": interaction.status}


@router.post("/interactions/{interaction_id}/listen", response={200: dict})
async def post_listen(request, interaction_id: UUID):
    """Listen to a live call without being heard. Supervisors only.

    Used by: no app calls it now; both use ``POST
    /interactions/{id}/interventions``.
    """

    if request.auth.role != "supervisor":
        raise kora_http(PermissionDeniedError("Only a supervisor can listen."))

    organisation_id, user_id = principal_ids(request)

    try:
        return await listen_to_interaction(
            organisation_id=organisation_id,
            user_id=user_id,
            interaction_id=interaction_id,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc

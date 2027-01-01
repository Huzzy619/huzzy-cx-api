"""Voice leg controls for desk agents (M07): active call, rejoin, end, hold, resume.
Ring acknowledgements from phones (M08)."""

from uuid import UUID

from ninja import Router
from ninja.errors import HttpError

from apps.agents.schemas import ActiveCallOut, CallStateOut, RejoinOut
from apps.agents.utils import principal_ids
from apps.common import rate_limits
from apps.common.exceptions import KoraError
from apps.common.http import kora_http
from apps.common.security import UniversalAuthBearer
from apps.routing import calls, rings
from apps.routing.services import call_controls
from apps.routing.services.desk import agent_for_principal

# Signed-in people only: these routes check who the person is, not a scope.
router = Router(tags=["calls"], auth=UniversalAuthBearer(allow_api_keys=False))


async def _agent(request):
    organisation_id, user_id = principal_ids(request)
    return await agent_for_principal(organisation_id=organisation_id, user_id=user_id)


@router.get("/workspace/calls/active", response=list[ActiveCallOut])
async def get_active_calls(request):
    """This phone's live call after a crash or kill (MOB-CALL-31). Empty on web.

    Used by: mobile app start.
    """

    try:
        agent = await _agent(request)
    except KoraError:
        return []
    return await calls.active_calls(
        organisation_id=agent.organisation_id,
        agent_id=agent.id,
        device_session_id=request.auth.device_session_id,
    )


@router.post("/workspace/calls/{interaction_id}/rejoin", response={200: RejoinOut})
async def post_rejoin(request, interaction_id: UUID):
    """Join a live call again after the app was closed or lost its connection.

    Used by: mobile call screen.
    """

    try:
        return await call_controls.rejoin_call(
            agent=await _agent(request),
            interaction_id=interaction_id,
            device_session_id=request.auth.device_session_id,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc


@router.post("/workspace/calls/{interaction_id}/end", response={200: CallStateOut})
async def post_end(request, interaction_id: UUID):
    """End the call for everyone.

    Used by: mobile call screen.
    """

    try:
        return await call_controls.end_call(
            agent=await _agent(request), interaction_id=interaction_id
        )
    except KoraError as exc:
        raise kora_http(exc) from exc


@router.post("/interactions/{interaction_id}/hold", response={200: CallStateOut})
async def post_hold(request, interaction_id: UUID):
    """Put the customer on hold.

    Used by: mobile call screen.
    """

    try:
        return await call_controls.hold_call(
            agent=await _agent(request),
            interaction_id=interaction_id,
            user_id=request.auth.user_id,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc


@router.post("/interactions/{interaction_id}/resume", response={200: CallStateOut})
async def post_resume(request, interaction_id: UUID):
    """Take the customer off hold.

    Used by: mobile call screen.
    """

    try:
        return await call_controls.resume_call(
            agent=await _agent(request),
            interaction_id=interaction_id,
            user_id=request.auth.user_id,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc


@router.post("/workspace/rings/{ring_id}/delivered", response={204: None})
async def post_ring_delivered(request, ring_id: UUID):
    """The phone is showing the incoming call (MOB-BE-46).

    Used by: mobile incoming call screen, no button of its own.
    """

    _organisation_id, user_id = principal_ids(request)
    await rate_limits.check(request, "ring_delivered", user_id=user_id)
    ring = await rings.mark_delivered(ring_id=ring_id, user_id=user_id)
    if ring is None:
        raise HttpError(404, "Ring not found.")

    return 204, None

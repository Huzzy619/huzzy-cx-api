"""Escalation-agent presence routes."""

from ninja import Router

from apps.agents.schemas import PresenceRead, PresenceStatusInput
from apps.agents.services.presence import (
    GetPresenceService,
    HeartbeatPresenceService,
    UpdatePresenceService,
)
from apps.common.security import UniversalAuthBearer

# Signed-in people only: these routes check who the person is, not a scope.
router = Router(tags=["agents"], auth=UniversalAuthBearer(allow_api_keys=False))


def _principal(request) -> dict:
    return {
        "organisation_id": request.auth.organisation_id,
        "user_id": request.auth.user_id,
        "role": request.auth.role,
        "device_session_id": request.auth.device_session_id,
    }


@router.get("/presence", response=PresenceRead)
async def get_agent_presence(request):
    """Whether the signed-in person is available for work.

    Used by: mobile Desk.
    """

    return await GetPresenceService(**_principal(request)).process()


@router.put("/presence", response=PresenceRead)
async def put_agent_presence(request, payload: PresenceStatusInput):
    """Go available, busy or away. It lapses if the app stops sending heartbeats.

    Used by: web availability control in the header and Omnichannel; mobile Desk.
    """

    return await UpdatePresenceService(
        **_principal(request),
        status=payload.status,
        ttl_seconds=payload.ttl_seconds,
    ).process()


@router.post("/presence/heartbeat", response=PresenceRead)
async def post_presence_heartbeat(request):
    """Say the person is still here, so their availability doesn't lapse.

    Used by: web availability control, on a timer; mobile Desk, on a timer.
    """

    return await HeartbeatPresenceService(**_principal(request)).process()

"""Supervisor interventions (S26 · SPACE-20, INT-80/81).

POST   /interactions/{id}/interventions   {mode}  -> token + state
GET    /interactions/{id}/interventions           -> open interventions
PATCH  /interventions/{id}                {mode}  -> changed in place
POST   /interventions/{id}/sync                   -> re-apply the audience
DELETE /interventions/{id}                        -> stopped
POST   /interactions/{id}/takeover                -> own a digital conversation (M09)
"""

from uuid import UUID

from ninja import Router

from apps.agents.schemas import InterventionInput, InterventionOut, TakeoverOut
from apps.agents.services.intervention import (
    active_interventions,
    change_intervention,
    start_intervention,
    stop_intervention,
    sync_intervention,
)
from apps.agents.services.takeover import take_over_conversation
from apps.agents.utils import principal_ids
from apps.common.exceptions import KoraError
from apps.common.http import kora_http
from apps.common.security import UniversalAuthBearer

# Signed-in people only: these routes check who the person is, not a scope.
router = Router(tags=["interventions"], auth=UniversalAuthBearer(allow_api_keys=False))


@router.post(
    "/interactions/{interaction_id}/interventions",
    response={200: InterventionOut},
    exclude_none=True,
)
async def post_intervention(request, interaction_id: UUID, payload: InterventionInput):
    """Join a live conversation as a supervisor: listen, coach the agent, or speak to
    everyone.

    Used by: web Floor, conversation page and Intervene; mobile Floor.
    """

    organisation_id, user_id = principal_ids(request)
    try:
        return await start_intervention(
            organisation_id=organisation_id,
            user_id=user_id,
            role=request.auth.role or "",
            interaction_id=interaction_id,
            mode=payload.mode,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc


@router.get(
    "/interactions/{interaction_id}/interventions",
    response={200: list[InterventionOut]},
    exclude_none=True,
)
async def list_interventions(request, interaction_id: UUID):
    """The supervisors on a conversation now.

    Used by: no app calls it yet; the apps follow live updates.
    """

    organisation_id, _ = principal_ids(request)
    return await active_interventions(
        organisation_id=organisation_id, interaction_id=interaction_id
    )


@router.patch(
    "/interventions/{intervention_id}",
    response={200: InterventionOut},
    exclude_none=True,
)
async def patch_intervention(
    request, intervention_id: UUID, payload: InterventionInput
):
    """Switch between listening, coaching and speaking without leaving.

    Used by: web intervention dock on every /app page; mobile Intervention.
    """

    organisation_id, user_id = principal_ids(request)
    try:
        return await change_intervention(
            organisation_id=organisation_id,
            user_id=user_id,
            role=request.auth.role or "",
            intervention_id=intervention_id,
            mode=payload.mode,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc


@router.post(
    "/interventions/{intervention_id}/sync",
    response={200: InterventionOut},
    exclude_none=True,
)
async def post_sync(request, intervention_id: UUID):
    """Apply who can hear the supervisor again, once their browser or phone has joined
    with its microphone.

    Used by: web intervention dock; mobile Intervention.
    """

    organisation_id, user_id = principal_ids(request)
    try:
        return await sync_intervention(
            organisation_id=organisation_id,
            user_id=user_id,
            intervention_id=intervention_id,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc


@router.delete(
    "/interventions/{intervention_id}",
    response={200: InterventionOut},
    exclude_none=True,
)
async def delete_intervention(request, intervention_id: UUID):
    """Leave the conversation.

    Used by: web intervention dock and Intervene; mobile call screens.
    """

    organisation_id, user_id = principal_ids(request)
    try:
        return await stop_intervention(
            organisation_id=organisation_id,
            user_id=user_id,
            intervention_id=intervention_id,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc


@router.post("/interactions/{interaction_id}/takeover", response={200: TakeoverOut})
async def post_takeover(request, interaction_id: UUID):
    """Take a conversation over from the AI agent or a colleague.

    Used by: mobile Floor.
    """

    organisation_id, user_id = principal_ids(request)
    try:
        return await take_over_conversation(
            organisation_id=organisation_id,
            user_id=user_id,
            role=request.auth.role or "",
            interaction_id=interaction_id,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc

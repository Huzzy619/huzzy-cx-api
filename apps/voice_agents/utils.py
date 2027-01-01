"""Small helpers for voice agent HTTP views: error bodies and response shaping."""

from django.http import JsonResponse

from apps.common.exceptions import KoraError
from apps.voice_agents.models import VoiceAgentVersion
from apps.voice_agents.schemas import ScenarioIn
from apps.voice_agents.services.studio.operations import GetStudioAgentService


def studio_error(exc: KoraError):
    body: dict = {"detail": exc.message, "code": exc.code}
    for key in ("reasons", "gate", "draft_hash", "required", "balance"):
        if key in exc.context:
            body[key] = exc.context[key]

    return JsonResponse(body, status=exc.http_status)


async def studio_agent(request, agent_id):
    """The caller's organisation's agent, or 404."""

    return await GetStudioAgentService(
        organisation_id=request.auth.organisation_id, agent_id=agent_id
    ).process()


def actor_id(request):
    return getattr(request.auth, "user_id", None)


def version_out(row: VoiceAgentVersion | None) -> dict | None:
    if row is None:
        return None
    return {
        "id": row.id,
        "version": row.version,
        "status": row.status,
        "config": row.config,
        "published_at": row.published_at,
        "updated_at": row.updated_at,
    }


def studio_state_out(state: dict) -> dict:
    return {
        "draft": version_out(state["draft"]),
        "live": version_out(state["live"]),
        "changes_ahead": state["changes_ahead"],
        "draft_hash": state["draft_hash"],
        "live_hash": state["live_hash"],
        "saved": state.get("saved"),
    }


def scenario_data(payload: ScenarioIn) -> dict:
    data = payload.dict(exclude_unset=True)

    if payload.assertions is not None:
        data["assertions"] = payload.assertions.dict(exclude_none=True)

    return data

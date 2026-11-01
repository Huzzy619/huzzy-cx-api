"""Public voice-agent configuration routes."""

from __future__ import annotations

from uuid import UUID

from ninja import Router
from ninja.errors import HttpError

from apps.common.exceptions import KoraError
from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer
from apps.voice_agents.schemas import (
    VoiceAgentCreateInput,
    VoiceAgentRead,
    VoiceAgentVersionCreateInput,
    VoiceAgentVersionRead,
)
from apps.voice_agents.services.control import (
    CreateVoiceAgentService,
    CreateVoiceAgentVersionService,
    GetVoiceAgentService,
    ListVoiceAgentsService,
    PublishVoiceAgentService,
)

router = Router(tags=["voice-agents"], auth=UniversalAuthBearer())


def _http(exc: KoraError) -> HttpError:
    return HttpError(exc.http_status, exc.message)


@router.get("", response=list[VoiceAgentRead])
async def list_agents(request):
    request.auth.require(Permission.VOICE_AGENTS_READ)
    return await ListVoiceAgentsService(
        organisation_id=request.auth.organisation_id
    ).process()


@router.post("", response={201: VoiceAgentRead})
async def create_agent(request, payload: VoiceAgentCreateInput):
    request.auth.require(Permission.VOICE_AGENTS_EDIT)
    try:
        agent = await CreateVoiceAgentService(
            organisation_id=request.auth.organisation_id, payload=payload
        ).process()
    except KoraError as exc:
        raise _http(exc) from exc
    return 201, agent


@router.get("/{agent_id}", response=VoiceAgentRead)
async def get_agent(request, agent_id: UUID):
    request.auth.require(Permission.VOICE_AGENTS_READ)
    return await GetVoiceAgentService(
        organisation_id=request.auth.organisation_id, agent_id=agent_id
    ).process()


@router.post("/{agent_id}/versions", response={201: VoiceAgentVersionRead})
async def create_version(
    request, agent_id: UUID, payload: VoiceAgentVersionCreateInput
):
    request.auth.require(Permission.VOICE_AGENTS_EDIT)
    try:
        version = await CreateVoiceAgentVersionService(
            organisation_id=request.auth.organisation_id,
            agent_id=agent_id,
            payload=payload,
        ).process()
    except KoraError as exc:
        raise _http(exc) from exc
    return 201, version


@router.post("/{agent_id}/publish", response=VoiceAgentVersionRead)
async def publish_version(
    request, agent_id: UUID, version_id: UUID | None = None
):
    request.auth.require(Permission.VOICE_AGENTS_PUBLISH)
    try:
        return await PublishVoiceAgentService(
            organisation_id=request.auth.organisation_id,
            agent_id=agent_id,
            version_id=version_id,
            actor=request.auth,
        ).process()
    except KoraError as exc:
        raise _http(exc) from exc

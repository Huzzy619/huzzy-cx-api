"""Public voice-agent configuration routes."""

from __future__ import annotations

from uuid import UUID

from ninja import Router
from ninja.errors import HttpError
from ninja.pagination import paginate

from apps.common.exceptions import KoraError
from apps.common.pagination import PageEnvelope
from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer
from apps.voice_agents.schemas import (
    ChatTestInput,
    ChatTestOutput,
    CloudSimulationRunInput,
    CloudSimulationRunRead,
    DeriveScenarioInput,
    EndSimulationSessionInput,
    EndSimulationSessionOutput,
    PublishChecklistInput,
    PublishChecklistOutput,
    RefinePromptInput,
    RefinePromptOutput,
    ScenarioGroupCreateInput,
    ScenarioGroupRead,
    ScenariosExportOutput,
    StartSimulationSessionInput,
    StartSimulationSessionOutput,
    VoiceAgentCreateInput,
    VoiceAgentRead,
    VoiceAgentVersionCreateInput,
    VoiceAgentVersionRead,
)
from apps.voice_agents.services.control import (
    ChatTestService,
    CreateScenarioGroupService,
    CreateVoiceAgentService,
    CreateVoiceAgentVersionService,
    DeriveScenarioService,
    EndSimulationSessionService,
    ExportScenariosService,
    GetCloudSimulationRunService,
    GetVoiceAgentService,
    ListScenarioGroupsService,
    ListVoiceAgentsService,
    PublishChecklistService,
    PublishVoiceAgentService,
    RefinePromptService,
    StartCloudSimulationRunService,
    StartSimulationSessionService,
)

router = Router(tags=["voice-agents"], auth=UniversalAuthBearer())


def _http(exc: KoraError) -> HttpError:
    return HttpError(exc.http_status, exc.message)


@router.get("", response=list[VoiceAgentRead])
@paginate(PageEnvelope)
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


@router.get("/{agent_id}/versions/latest", response=VoiceAgentVersionRead)
async def latest_version(request, agent_id: UUID):
    """Return newest draft config, else the active published version."""

    request.auth.require(Permission.VOICE_AGENTS_READ)
    from apps.voice_agents.repositories.voice_agent import (
        voice_agent_version_repository,
    )

    agent = await GetVoiceAgentService(
        organisation_id=request.auth.organisation_id, agent_id=agent_id
    ).process()
    version = await voice_agent_version_repository.latest_for_agent(agent)
    if version is None:
        raise HttpError(404, "No versions for this voice agent yet.")
    return version


@router.post("/{agent_id}/publish", response=VoiceAgentVersionRead)
async def publish_version(request, agent_id: UUID, version_id: UUID | None = None):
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


@router.post(
    "/{agent_id}/start-session",
    response=StartSimulationSessionOutput,
)
async def start_session(
    request,
    agent_id: UUID,
    payload: StartSimulationSessionInput | None = None,
):
    """Browser test call: dispatch worker + mint LiveKit join token."""

    request.auth.require(Permission.VOICE_AGENTS_EDIT)
    try:
        result = await StartSimulationSessionService(
            organisation_id=request.auth.organisation_id,
            agent_id=agent_id,
            payload=payload or StartSimulationSessionInput(),
            actor=request.auth,
        ).process()
    except KoraError as exc:
        raise _http(exc) from exc
    return StartSimulationSessionOutput(
        token=result.token,
        room_name=result.room_name,
        livekit_url=result.livekit_url,
        voice_agent_version_id=result.voice_agent_version_id,
        provider_call_id=result.provider_call_id,
    )


@router.post(
    "/{agent_id}/end-session",
    response=EndSimulationSessionOutput,
)
async def end_session(
    request,
    agent_id: UUID,
    payload: EndSimulationSessionInput,
):
    """End an included Kora browser test call started via start-session."""

    request.auth.require(Permission.VOICE_AGENTS_EDIT)
    try:
        result = await EndSimulationSessionService(
            organisation_id=request.auth.organisation_id,
            agent_id=agent_id,
            payload=payload,
        ).process()
    except KoraError as exc:
        raise _http(exc) from exc
    return EndSimulationSessionOutput(**result)


@router.post("/{agent_id}/test-chat", response=ChatTestOutput)
async def test_chat(request, agent_id: UUID, payload: ChatTestInput):
    request.auth.require(Permission.VOICE_AGENTS_EDIT)
    try:
        result = await ChatTestService(
            organisation_id=request.auth.organisation_id,
            agent_id=agent_id,
            payload=payload,
        ).process()
    except KoraError as exc:
        raise _http(exc) from exc
    return ChatTestOutput(**result)


@router.post("/{agent_id}/publish-checklist", response=PublishChecklistOutput)
async def publish_checklist(request, agent_id: UUID, payload: PublishChecklistInput):
    request.auth.require(Permission.VOICE_AGENTS_READ)
    try:
        result = await PublishChecklistService(
            organisation_id=request.auth.organisation_id,
            agent_id=agent_id,
            payload=payload,
        ).process()
    except KoraError as exc:
        raise _http(exc) from exc
    return PublishChecklistOutput(**result)


@router.post("/{agent_id}/refine-prompt", response=RefinePromptOutput)
async def refine_prompt(request, agent_id: UUID, payload: RefinePromptInput):
    request.auth.require(Permission.VOICE_AGENTS_EDIT)
    try:
        result = await RefinePromptService(
            organisation_id=request.auth.organisation_id,
            agent_id=agent_id,
            payload=payload,
        ).process()
    except KoraError as exc:
        raise _http(exc) from exc
    return RefinePromptOutput(**result)


@router.get("/{agent_id}/scenarios", response=list[ScenarioGroupRead])
async def list_scenarios(request, agent_id: UUID):
    request.auth.require(Permission.VOICE_AGENTS_READ)
    rows = await ListScenarioGroupsService(
        organisation_id=request.auth.organisation_id, agent_id=agent_id
    ).process()
    return [
        ScenarioGroupRead(
            id=row.id,
            name=row.name,
            scenarios=row.scenarios,
            is_builtin=row.is_builtin,
        )
        for row in rows
    ]


@router.post("/{agent_id}/scenarios", response={201: ScenarioGroupRead})
async def create_scenario(request, agent_id: UUID, payload: ScenarioGroupCreateInput):
    request.auth.require(Permission.VOICE_AGENTS_EDIT)
    try:
        row = await CreateScenarioGroupService(
            organisation_id=request.auth.organisation_id,
            agent_id=agent_id,
            payload=payload,
        ).process()
    except KoraError as exc:
        raise _http(exc) from exc
    return 201, ScenarioGroupRead(
        id=row.id,
        name=row.name,
        scenarios=row.scenarios,
        is_builtin=row.is_builtin,
    )


@router.post("/{agent_id}/scenarios/derive", response={201: ScenarioGroupRead})
async def derive_scenario(request, agent_id: UUID, payload: DeriveScenarioInput):
    request.auth.require(Permission.VOICE_AGENTS_EDIT)
    try:
        row = await DeriveScenarioService(
            organisation_id=request.auth.organisation_id,
            agent_id=agent_id,
            payload=payload,
        ).process()
    except KoraError as exc:
        raise _http(exc) from exc
    return 201, ScenarioGroupRead(
        id=row.id,
        name=row.name,
        scenarios=row.scenarios,
        is_builtin=row.is_builtin,
    )


@router.get("/{agent_id}/scenarios/export", response=ScenariosExportOutput)
async def export_scenarios(request, agent_id: UUID):
    request.auth.require(Permission.VOICE_AGENTS_READ)
    try:
        result = await ExportScenariosService(
            organisation_id=request.auth.organisation_id, agent_id=agent_id
        ).process()
    except KoraError as exc:
        raise _http(exc) from exc
    return ScenariosExportOutput(**result)


@router.post(
    "/{agent_id}/simulations/runs",
    response=CloudSimulationRunRead,
)
async def start_cloud_run(request, agent_id: UUID, payload: CloudSimulationRunInput):
    request.auth.require(Permission.VOICE_AGENTS_EDIT)
    try:
        run = await StartCloudSimulationRunService(
            organisation_id=request.auth.organisation_id,
            agent_id=agent_id,
            payload=payload,
            actor=request.auth,
        ).process()
    except KoraError as exc:
        raise _http(exc) from exc
    return CloudSimulationRunRead(
        id=run.id,
        status=run.status,
        mode=run.mode,
        livekit_run_id=run.livekit_run_id,
        credits_held=run.credits_held,
        credits_settled=run.credits_settled,
        summary=run.summary or {},
        error=run.error,
        voice_agent_version_id=run.voice_agent_version_id,
        scenario_group_id=run.scenario_group_id,
    )


@router.get(
    "/{agent_id}/simulations/runs/{run_id}",
    response=CloudSimulationRunRead,
)
async def get_cloud_run(request, agent_id: UUID, run_id: UUID):
    request.auth.require(Permission.VOICE_AGENTS_READ)
    try:
        run = await GetCloudSimulationRunService(
            organisation_id=request.auth.organisation_id, run_id=run_id
        ).process()
    except KoraError as exc:
        raise _http(exc) from exc
    if str(run.voice_agent_id) != str(agent_id):
        raise HttpError(404, "Simulation run not found.")
    return CloudSimulationRunRead(
        id=run.id,
        status=run.status,
        mode=run.mode,
        livekit_run_id=run.livekit_run_id,
        credits_held=run.credits_held,
        credits_settled=run.credits_settled,
        summary=run.summary or {},
        error=run.error,
        voice_agent_version_id=run.voice_agent_version_id,
        scenario_group_id=run.scenario_group_id,
    )

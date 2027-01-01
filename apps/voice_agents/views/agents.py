"""Voice-agent configuration routes for the console.

An API key may only list and read agents, and gets ``PublicVoiceAgentRead``.
Every other route can show or change instructions, so it refuses keys.
"""

from uuid import UUID

from asgiref.sync import sync_to_async
from django.conf import settings
from django.http import JsonResponse
from ninja import File, Form, Router
from ninja.errors import HttpError
from ninja.files import UploadedFile
from ninja.pagination import paginate
from pydantic import ValidationError as PydanticValidationError

from apps.common.exceptions import KoraError
from apps.common.http import kora_http
from apps.common.pagination import PageEnvelope
from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer, require_permission
from apps.voice_agents.cache import voice_agent_cache, voice_agents_cache
from apps.voice_agents.provider_catalog import public_catalog
from apps.voice_agents.schemas import (
    ChatTestInput,
    ChatTestOutput,
    DeriveScenarioInput,
    EndSimulationSessionInput,
    EndSimulationSessionOutput,
    ProviderCatalogOutput,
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
    GetPublicVoiceAgentService,
    GetVoiceAgentService,
    ListPublicVoiceAgentsService,
    ListScenarioGroupsService,
    ListVoiceAgentsService,
    PublishChecklistService,
    PublishVoiceAgentService,
    RefinePromptService,
    StartSimulationSessionService,
)
from apps.voice_agents.services.testing.chat_test_files import MAX_FILE_MB, SentFile

router = Router(tags=["voice-agents"], auth=UniversalAuthBearer(allow_api_keys=False))
keys_too = UniversalAuthBearer()


@router.get("/provider-catalog", response=ProviderCatalogOutput)
@require_permission(Permission.VOICE_AGENTS_READ)
async def get_provider_catalog(request):
    """Curated LLM / STT / TTS / ambient options for the Designer.

    Used by: web Agent Studio, Voice & conversation and Advanced sections.
    """

    return public_catalog(
        custom_endpoints=[{"id": row} for row in settings.VOICE_CUSTOM_ENDPOINT_IDS]
    )


# ``exclude_unset`` keeps the console's own fields out of what a key receives.
@router.get("", response=list[VoiceAgentRead], auth=keys_too, exclude_unset=True)
@paginate(PageEnvelope)
@require_permission(Permission.VOICE_AGENTS_READ)
async def list_agents(request):
    """The organisation's AI agents. An API key gets the smaller public shape.

    Used by: web Voice agents (/app/designer/voice-agents), Overview, New campaign
    and routing dialogs; mobile Agents; also the public API, with an API key.
    """

    org_id = request.auth.organisation_id

    if request.auth.api_key_id:
        return await ListPublicVoiceAgentsService(organisation_id=org_id).process()

    return await voice_agents_cache.aget_or_build(
        lambda: ListVoiceAgentsService(organisation_id=org_id).process(),
        scope_id=org_id,
    )


@router.post("", response={201: VoiceAgentRead})
@require_permission(Permission.VOICE_AGENTS_EDIT)
async def create_agent(request, payload: VoiceAgentCreateInput):
    """Create an empty agent. The console creates agents from templates instead.

    Used by: no app calls it yet.
    """

    try:
        agent = await CreateVoiceAgentService(
            organisation_id=request.auth.organisation_id, payload=payload
        ).process()
    except KoraError as exc:
        raise kora_http(exc) from exc

    return 201, agent


@router.get("/{agent_id}", response=VoiceAgentRead, auth=keys_too, exclude_unset=True)
@require_permission(Permission.VOICE_AGENTS_READ)
async def get_agent(request, agent_id: UUID):
    """One AI agent and its published version.

    An API key gets the smaller public shape.

    Used by: web Agent Studio; mobile agent page; also the public API, with an API
    key.
    """

    org_id = request.auth.organisation_id

    if request.auth.api_key_id:
        return await GetPublicVoiceAgentService(
            organisation_id=org_id, agent_id=agent_id
        ).process()

    return await voice_agent_cache.aget_or_build(
        lambda: GetVoiceAgentService(
            organisation_id=org_id, agent_id=agent_id
        ).process(),
        agent_id,
        scope_id=org_id,
    )


@router.post("/{agent_id}/versions", response={201: VoiceAgentVersionRead})
@require_permission(Permission.VOICE_AGENTS_EDIT)
async def create_version(
    request, agent_id: UUID, payload: VoiceAgentVersionCreateInput
):
    """Add a version with a full setup.

    The studio saves through the draft routes instead.

    Used by: no app calls it yet.
    """

    try:
        version = await CreateVoiceAgentVersionService(
            organisation_id=request.auth.organisation_id,
            agent_id=agent_id,
            payload=payload,
        ).process()
    except KoraError as exc:
        raise kora_http(exc) from exc

    return 201, version


@router.get("/{agent_id}/versions/latest", response=VoiceAgentVersionRead)
@require_permission(Permission.VOICE_AGENTS_READ)
async def latest_version(request, agent_id: UUID):
    """Return newest draft config, else the active published version.

    Used by: no app calls it yet; the studio reads the draft.
    """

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
@require_permission(Permission.VOICE_AGENTS_PUBLISH)
async def publish_version(
    request,
    agent_id: UUID,
    version_id: UUID | None = None,
    acknowledgement: str = "",
):
    """Publish a version. The suite gate (STUDIO-33) answers 409 with reasons.

    Used by: web Agent Studio, Publish.
    """

    from apps.voice_agents.services.testing.suites import PublishGateError

    try:
        return await PublishVoiceAgentService(
            organisation_id=request.auth.organisation_id,
            agent_id=agent_id,
            version_id=version_id,
            actor=request.auth,
            acknowledgement=acknowledgement,
        ).process()
    except PublishGateError as exc:
        return JsonResponse(
            {
                "detail": exc.message,
                "code": exc.code,
                "reasons": exc.context.get("reasons", []),
                "gate": exc.context.get("gate"),
            },
            status=409,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc


@router.post(
    "/{agent_id}/start-session",
    response=StartSimulationSessionOutput,
)
@require_permission(Permission.VOICE_AGENTS_EDIT)
async def start_session(
    request,
    agent_id: UUID,
    payload: StartSimulationSessionInput | None = None,
):
    """Browser test call: start the agent and return the details to join the call.

    Used by: web Agent Studio > Try it > Call.
    """

    try:
        result = await StartSimulationSessionService(
            organisation_id=request.auth.organisation_id,
            agent_id=agent_id,
            payload=payload or StartSimulationSessionInput(),
            actor=request.auth,
        ).process()
    except KoraError as exc:
        raise kora_http(exc) from exc

    return StartSimulationSessionOutput(
        token=result.token,
        room_name=result.room_name,
        media_url=result.media_url,
        voice_agent_version_id=result.voice_agent_version_id,
        provider_call_id=result.provider_call_id,
    )


@router.post(
    "/{agent_id}/end-session",
    response=EndSimulationSessionOutput,
)
@require_permission(Permission.VOICE_AGENTS_EDIT)
async def end_session(
    request,
    agent_id: UUID,
    payload: EndSimulationSessionInput,
):
    """End an included Kora browser test call started via start-session.

    Used by: web Agent Studio > Try it > Call.
    """

    try:
        result = await EndSimulationSessionService(
            organisation_id=request.auth.organisation_id,
            agent_id=agent_id,
            payload=payload,
        ).process()
    except KoraError as exc:
        raise kora_http(exc) from exc

    return EndSimulationSessionOutput(**result)


@router.post("/{agent_id}/test-chat", response=ChatTestOutput)
@require_permission(Permission.VOICE_AGENTS_EDIT)
async def test_chat(request, agent_id: UUID, payload: ChatTestInput):
    """Send the draft agent a test message and get its answer, without a real
    conversation.

    Used by: web Agent Studio > Try it > Chat.
    """

    try:
        result = await ChatTestService(
            organisation_id=request.auth.organisation_id,
            agent_id=agent_id,
            payload=payload,
        ).process()
    except KoraError as exc:
        raise kora_http(exc) from exc

    return ChatTestOutput(**result)


@router.post("/{agent_id}/test-chat/files", response=ChatTestOutput)
@require_permission(Permission.VOICE_AGENTS_EDIT)
async def test_chat_with_files(
    request,
    agent_id: UUID,
    chat: Form[str],
    files: File[list[UploadedFile]],
):
    """A test message with photos or voice notes.

    A form holds text only, so ``chat`` is a ``ChatTestInput`` as JSON.

    Used by: web Agent Studio > Try it > Chat, attachments.
    """

    try:
        payload = ChatTestInput.model_validate_json(chat)
    except PydanticValidationError as exc:
        raise HttpError(422, "The test message could not be read.") from exc

    try:
        result = await ChatTestService(
            organisation_id=request.auth.organisation_id,
            agent_id=agent_id,
            payload=payload,
            files=[
                SentFile(file.name or "", file.content_type or "", await _bytes(file))
                for file in files
            ],
        ).process()
    except KoraError as exc:
        raise kora_http(exc) from exc

    return ChatTestOutput(**result)


async def _bytes(file: UploadedFile) -> bytes:
    """One byte over the limit is enough to refuse a file that is too large."""

    limit = MAX_FILE_MB * 1024 * 1024
    return await sync_to_async(file.read)(limit + 1)


@router.post("/{agent_id}/publish-checklist", response=PublishChecklistOutput)
@require_permission(Permission.VOICE_AGENTS_READ)
async def publish_checklist(request, agent_id: UUID, payload: PublishChecklistInput):
    """What still has to be fixed before an agent can go live.

    Used by: web Agent Studio, checklist beside Publish.
    """

    try:
        result = await PublishChecklistService(
            organisation_id=request.auth.organisation_id,
            agent_id=agent_id,
            payload=payload,
        ).process()
    except KoraError as exc:
        raise kora_http(exc) from exc

    return PublishChecklistOutput(**result)


@router.post("/{agent_id}/refine-prompt", response=RefinePromptOutput)
@require_permission(Permission.VOICE_AGENTS_EDIT)
async def refine_prompt(request, agent_id: UUID, payload: RefinePromptInput):
    """Suggest better instructions for an agent. Saves nothing.

    Used by: web Agent Studio > Basics, Improve.
    """

    try:
        result = await RefinePromptService(
            organisation_id=request.auth.organisation_id,
            agent_id=agent_id,
            payload=payload,
        ).process()
    except KoraError as exc:
        raise kora_http(exc) from exc

    return RefinePromptOutput(**result)


@router.get("/{agent_id}/scenarios", response=list[ScenarioGroupRead])
@require_permission(Permission.VOICE_AGENTS_READ)
async def list_scenarios(request, agent_id: UUID):
    """An agent's older scenario groups. The studio uses the ``/suite`` routes instead.

    Used by: no app calls it now.
    """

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
@require_permission(Permission.VOICE_AGENTS_EDIT)
async def create_scenario(request, agent_id: UUID, payload: ScenarioGroupCreateInput):
    """Add an older-style scenario group.

    The studio uses the ``/suite`` routes instead.

    Used by: no app calls it now.
    """

    try:
        row = await CreateScenarioGroupService(
            organisation_id=request.auth.organisation_id,
            agent_id=agent_id,
            payload=payload,
        ).process()
    except KoraError as exc:
        raise kora_http(exc) from exc

    return 201, ScenarioGroupRead(
        id=row.id,
        name=row.name,
        scenarios=row.scenarios,
        is_builtin=row.is_builtin,
    )


@router.post("/{agent_id}/scenarios/derive", response={201: ScenarioGroupRead})
@require_permission(Permission.VOICE_AGENTS_EDIT)
async def derive_scenario(request, agent_id: UUID, payload: DeriveScenarioInput):
    """Turn a past conversation into an older-style scenario group.

    Used by: no app calls it now; the console uses ``/suite/scenarios/derive``.
    """

    try:
        row = await DeriveScenarioService(
            organisation_id=request.auth.organisation_id,
            agent_id=agent_id,
            payload=payload,
        ).process()
    except KoraError as exc:
        raise kora_http(exc) from exc

    return 201, ScenarioGroupRead(
        id=row.id,
        name=row.name,
        scenarios=row.scenarios,
        is_builtin=row.is_builtin,
    )


@router.get("/{agent_id}/scenarios/export", response=ScenariosExportOutput)
@require_permission(Permission.VOICE_AGENTS_READ)
async def export_scenarios(request, agent_id: UUID):
    """Download an agent's older scenario groups.

    Used by: no app calls it now.
    """

    try:
        result = await ExportScenariosService(
            organisation_id=request.auth.organisation_id, agent_id=agent_id
        ).process()
    except KoraError as exc:
        raise kora_http(exc) from exc

    return ScenariosExportOutput(**result)

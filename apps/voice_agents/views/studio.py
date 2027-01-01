"""Agent Studio routes: draft autosave, versions, rollback, lint, suites (S30/S31)."""

from uuid import UUID

from ninja import Router
from ninja.errors import HttpError

from apps.common.exceptions import KoraError
from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer, require_permission
from apps.voice_agents.schemas import (
    DeriveIn,
    DraftIn,
    LintIn,
    RollbackIn,
    ScenarioIn,
    ScenarioOut,
    StudioStateOut,
    SuiteRunIn,
    SuiteSettingsIn,
    VersionOut,
)
from apps.voice_agents.services.studio import drafts as studio
from apps.voice_agents.services.studio.operations import (
    GetSuiteSettingsService,
    ListSuiteRunsService,
    PublishGateService,
    RollbackService,
    UpdateSuiteSettingsService,
    resolve_version,
)
from apps.voice_agents.services.testing import suites
from apps.voice_agents.utils import (
    actor_id,
    scenario_data,
    studio_agent,
    studio_error,
    studio_state_out,
    version_out,
)

# Agent-scoped routes join the voice-agents router so paths shared with it
# (``/{agent_id}/versions``) resolve to one view per method.
from apps.voice_agents.views.agents import router  # noqa: E402

# Workspace-scoped suite routes, mounted at ``/suite``.
# Suites and settings show agents' instructions, so API keys are refused.
suite_router = Router(
    tags=["voice-agents"], auth=UniversalAuthBearer(allow_api_keys=False)
)


# ---------------------------------------------------------------------------
# S30: draft, versions, diff, rollback, lint
# ---------------------------------------------------------------------------


@router.get("/{agent_id}/draft", response=StudioStateOut)
@require_permission(Permission.VOICE_AGENTS_READ)
async def get_draft(request, agent_id: UUID):
    """The draft being edited, with what the studio needs to open: its revision and how
    it differs from the live version.

    Used by: web Agent Studio, when it opens.
    """

    agent = await studio_agent(request, agent_id)
    return studio_state_out(await studio.studio_state(voice_agent=agent))


@router.patch("/{agent_id}/draft", response=StudioStateOut)
@require_permission(Permission.VOICE_AGENTS_EDIT)
async def patch_draft(request, agent_id: UUID, payload: DraftIn):
    """Autosave (INT-43). Idempotent; 409 when the draft moved on elsewhere.

    Used by: web Agent Studio, as the person types.
    """

    agent = await studio_agent(request, agent_id)

    try:
        state = await studio.save_draft(
            voice_agent=agent, config=payload.config, base_hash=payload.base_hash
        )
    except KoraError as exc:
        return studio_error(exc)

    return studio_state_out(state)


@router.get("/{agent_id}/versions", response=list[dict])
@require_permission(Permission.VOICE_AGENTS_READ)
async def list_versions(request, agent_id: UUID):
    """An agent's versions, newest first.

    Used by: web Agent Studio > Versions.
    """

    agent = await studio_agent(request, agent_id)
    return await studio.list_versions(voice_agent=agent)


@router.get("/{agent_id}/versions/{a}/diff/{b}", response=dict)
@require_permission(Permission.VOICE_AGENTS_READ)
async def diff_versions(request, agent_id: UUID, a: str, b: str):
    """What changed between two versions.

    Used by: web Agent Studio > Versions, Compare.
    """

    agent = await studio_agent(request, agent_id)
    try:
        return await studio.diff_versions(voice_agent=agent, a=a, b=b)
    except KoraError as exc:
        return studio_error(exc)


@router.post("/{agent_id}/rollback", response=VersionOut)
@require_permission(Permission.VOICE_AGENTS_PUBLISH)
async def rollback(request, agent_id: UUID, payload: RollbackIn):
    """Publish an old version's config as a new version, through the gate.

    Used by: web Agent Studio > Versions, Roll back.
    """

    agent = await studio_agent(request, agent_id)

    try:
        published = await RollbackService(
            voice_agent=agent,
            version_ref=payload.version,
            acknowledgement=payload.acknowledgement,
            actor=request.auth,
        ).process()
    except KoraError as exc:
        return studio_error(exc)

    return version_out(published)


@router.post("/{agent_id}/lint", response=dict)
@require_permission(Permission.VOICE_AGENTS_READ)
async def lint(request, agent_id: UUID, payload: LintIn):
    """Warnings about a setup that would work badly, such as a tool the instructions
    never mention. Saves nothing.

    Used by: web Agent Studio, warnings beside each section.
    """

    agent = await studio_agent(request, agent_id)
    return {
        "items": await studio.lint_for_agent(voice_agent=agent, config=payload.config)
    }


# ---------------------------------------------------------------------------
# S31: suite scenarios, runs, gate
# ---------------------------------------------------------------------------


@router.get("/{agent_id}/suite/templates", response=list[dict])
@require_permission(Permission.VOICE_AGENTS_READ)
async def suite_templates(request, agent_id: UUID):
    """Ready-made test scenarios to start from.

    Used by: web Agent Studio > Try it > Suite.
    """

    await studio_agent(request, agent_id)
    return suites.TEMPLATES


@router.get("/{agent_id}/suite/scenarios", response=list[ScenarioOut])
@require_permission(Permission.VOICE_AGENTS_READ)
async def list_suite_scenarios(request, agent_id: UUID):
    """An agent's test scenarios.

    Used by: web Agent Studio > Try it > Suite.
    """

    agent = await studio_agent(request, agent_id)
    return await suites.list_scenarios(voice_agent=agent)


@router.post("/{agent_id}/suite/scenarios", response={201: ScenarioOut})
@require_permission(Permission.VOICE_AGENTS_EDIT)
async def create_suite_scenario(request, agent_id: UUID, payload: ScenarioIn):
    """Add a test scenario.

    Used by: web Agent Studio > Try it > Suite and Chat.
    """

    agent = await studio_agent(request, agent_id)

    try:
        row = await suites.create_scenario(
            voice_agent=agent, data=scenario_data(payload), actor_id=actor_id(request)
        )
    except KoraError as exc:
        return studio_error(exc)

    return 201, row


@router.post("/{agent_id}/suite/scenarios/derive", response={201: ScenarioOut})
@require_permission(Permission.VOICE_AGENTS_EDIT)
async def derive_suite_scenario(request, agent_id: UUID, payload: DeriveIn):
    """ "Add to test suite" from a conversation, PII-masked (INS-34, STUDIO-51).

    Used by: web conversation page (/app/interactions/[id]) and Agent Studio >
    Performance.
    """

    agent = await studio_agent(request, agent_id)

    try:
        row = await suites.derive_scenario(
            voice_agent=agent,
            interaction_id=payload.interaction_id,
            name=payload.name,
            actor_id=actor_id(request),
        )
    except KoraError as exc:
        return studio_error(exc)

    return 201, row


@router.patch("/{agent_id}/suite/scenarios/{scenario_id}", response=ScenarioOut)
@require_permission(Permission.VOICE_AGENTS_EDIT)
async def update_suite_scenario(
    request, agent_id: UUID, scenario_id: UUID, payload: ScenarioIn
):
    """Change a test scenario.

    Used by: web Agent Studio > Try it > Suite.
    """

    agent = await studio_agent(request, agent_id)
    try:
        return await suites.update_scenario(
            voice_agent=agent, scenario_id=scenario_id, data=scenario_data(payload)
        )
    except KoraError as exc:
        return studio_error(exc)


@router.delete("/{agent_id}/suite/scenarios/{scenario_id}", response={204: None})
@require_permission(Permission.VOICE_AGENTS_EDIT)
async def delete_suite_scenario(request, agent_id: UUID, scenario_id: UUID):
    """Delete a test scenario.

    Used by: web Agent Studio > Try it > Suite.
    """

    agent = await studio_agent(request, agent_id)

    try:
        await suites.delete_scenario(voice_agent=agent, scenario_id=scenario_id)
    except KoraError as exc:
        return studio_error(exc)

    return 204, None


@router.get("/{agent_id}/suite/usage", response=dict)
@require_permission(Permission.VOICE_AGENTS_READ)
async def suite_usage(request, agent_id: UUID, mode: str = "text"):
    """What running the suite would cost, before the person starts it.

    Used by: web Agent Studio > Try it > Suite, Run.
    """

    agent = await studio_agent(request, agent_id)
    return await suites.usage_quote(voice_agent=agent, mode=mode)


@router.post("/{agent_id}/suite-runs", response={202: dict})
@require_permission(Permission.VOICE_AGENTS_EDIT)
async def start_suite_run(request, agent_id: UUID, payload: SuiteRunIn):
    """Run every scenario against the draft. Progress arrives over the realtime socket.

    Used by: web Agent Studio > Try it > Suite, Run.
    """

    agent = await studio_agent(request, agent_id)

    try:
        run = await suites.start_suite_run(
            voice_agent=agent, mode=payload.mode, actor_id=actor_id(request)
        )
    except KoraError as exc:
        return studio_error(exc)

    await suites.publish_run_frame(run.id)
    return 202, {"id": str(run.id), "status": run.status, "total": run.total}


@router.get("/{agent_id}/suite-runs", response=list[dict])
@require_permission(Permission.VOICE_AGENTS_READ)
async def list_suite_runs(request, agent_id: UUID, limit: int = 10):
    """An agent's recent suite runs.

    Used by: web Agent Studio > Try it > Suite.
    """

    agent = await studio_agent(request, agent_id)
    return await ListSuiteRunsService(voice_agent=agent, limit=limit).process()


@router.get("/{agent_id}/publish-gate", response=dict)
@require_permission(Permission.VOICE_AGENTS_READ)
async def publish_gate(
    request, agent_id: UUID, version: str = "draft", acknowledgement: str = ""
):
    """What the publish modal shows before Confirm (STUDIO-33/43).

    Used by: web Agent Studio, Publish dialog.
    """

    agent = await studio_agent(request, agent_id)

    try:
        target = await resolve_version(agent, version)
    except KoraError as exc:
        return studio_error(exc)

    return await PublishGateService(
        voice_agent=agent, target=target, acknowledgement=acknowledgement
    ).process()


@suite_router.get("/agents", response=list[dict])
@require_permission(Permission.VOICE_AGENTS_READ)
async def agents_overview(request):
    """STUDIO-01 list columns that need studio data (draft, channels, suite).

    Used by: web Voice agents (/app/designer/voice-agents).
    """

    return await studio.agents_overview(organisation_id=request.auth.organisation_id)


@suite_router.get("/settings", response=dict)
@require_permission(Permission.VOICE_AGENTS_READ)
async def get_suite_settings(request):
    """Whether every scenario must pass before an agent can be published.

    Used by: no app screen yet.
    """

    return await GetSuiteSettingsService(
        organisation_id=request.auth.organisation_id
    ).process()


@suite_router.put("/settings", response=dict)
@require_permission(Permission.ORGANISATIONS_MANAGE)
async def put_suite_settings(request, payload: SuiteSettingsIn):
    """Choose whether every scenario must pass before an agent can be published.

    Used by: no app screen yet.
    """

    return await UpdateSuiteSettingsService(
        organisation_id=request.auth.organisation_id,
        publish_requires_all_pass=payload.publish_requires_all_pass,
    ).process()


@suite_router.get("/runs/{run_id}", response=dict)
@require_permission(Permission.VOICE_AGENTS_READ)
async def get_suite_run(request, run_id: UUID):
    """One suite run, with the result of each scenario.

    Used by: web Agent Studio > Try it > Suite.
    """

    try:
        run = await suites.get_run(
            organisation_id=request.auth.organisation_id, run_id=run_id
        )
    except KoraError as exc:
        raise HttpError(exc.http_status, exc.message) from exc

    return await suites.run_detail(run)

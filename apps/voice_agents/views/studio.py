"""Agent Studio routes: draft autosave, versions, rollback, lint, suites (S30/S31)."""

import logging
from datetime import datetime
from typing import Literal
from uuid import UUID

from django.http import Http404, JsonResponse
from ninja import Field, Router, Schema
from ninja.errors import HttpError

from apps.common.exceptions import KoraError
from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer, require_permission
from apps.voice_agents.models import VoiceAgent, VoiceAgentVersion
from apps.voice_agents.services import studio, suites
from apps.voice_agents.services.sessions import publish_voice_agent_version

logger = logging.getLogger(__name__)

# Agent-scoped routes join the voice-agents router so paths shared with it
# (``/{agent_id}/versions``) resolve to one view per method.
from apps.voice_agents.views.agents import router  # noqa: E402

# Workspace-scoped suite routes, mounted at ``/suite``.
suite_router = Router(tags=["voice-agents"], auth=UniversalAuthBearer())


def _error(exc: KoraError):
    body: dict = {"detail": exc.message, "code": exc.code}
    for key in ("reasons", "gate", "draft_hash", "required", "balance"):
        if key in exc.context:
            body[key] = exc.context[key]
    return JsonResponse(body, status=exc.http_status)


async def _agent(request, agent_id) -> VoiceAgent:
    agent = await VoiceAgent.objects.filter(
        organisation_id=request.auth.organisation_id, id=agent_id
    ).afirst()
    if agent is None:
        raise Http404
    return agent


def _actor_id(request):
    return getattr(request.auth, "user_id", None)


class VersionOut(Schema):
    id: UUID
    version: int
    status: str
    config: dict
    published_at: datetime | None = None
    updated_at: datetime | None = None


def _version(row: VoiceAgentVersion | None) -> dict | None:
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


def _state(state: dict) -> dict:
    return {
        "draft": _version(state["draft"]),
        "live": _version(state["live"]),
        "changes_ahead": state["changes_ahead"],
        "draft_hash": state["draft_hash"],
        "live_hash": state["live_hash"],
        "saved": state.get("saved"),
    }


class StudioStateOut(Schema):
    draft: VersionOut | None = None
    live: VersionOut | None = None
    changes_ahead: int
    draft_hash: str | None = None
    live_hash: str | None = None
    saved: bool | None = None


class DraftIn(Schema):
    config: dict
    base_hash: str | None = None


# ---------------------------------------------------------------------------
# S30: draft, versions, diff, rollback, lint
# ---------------------------------------------------------------------------


@router.get("/{agent_id}/draft", response=StudioStateOut)
@require_permission(Permission.VOICE_AGENTS_READ)
async def get_draft(request, agent_id: UUID):
    agent = await _agent(request, agent_id)
    return _state(await studio.studio_state(voice_agent=agent))


@router.patch("/{agent_id}/draft", response=StudioStateOut)
@require_permission(Permission.VOICE_AGENTS_EDIT)
async def patch_draft(request, agent_id: UUID, payload: DraftIn):
    """Autosave (INT-43). Idempotent; 409 when the draft moved on elsewhere."""

    agent = await _agent(request, agent_id)
    try:
        state = await studio.save_draft(
            voice_agent=agent, config=payload.config, base_hash=payload.base_hash
        )
    except KoraError as exc:
        return _error(exc)
    return _state(state)


@router.get("/{agent_id}/versions", response=list[dict])
@require_permission(Permission.VOICE_AGENTS_READ)
async def list_versions(request, agent_id: UUID):
    agent = await _agent(request, agent_id)
    return await studio.list_versions(voice_agent=agent)


@router.get("/{agent_id}/versions/{a}/diff/{b}", response=dict)
@require_permission(Permission.VOICE_AGENTS_READ)
async def diff_versions(request, agent_id: UUID, a: str, b: str):
    agent = await _agent(request, agent_id)
    try:
        return await studio.diff_versions(voice_agent=agent, a=a, b=b)
    except KoraError as exc:
        return _error(exc)


class RollbackIn(Schema):
    version: str = Field(min_length=1, max_length=64)
    acknowledgement: str = ""


@router.post("/{agent_id}/rollback", response=VersionOut)
@require_permission(Permission.VOICE_AGENTS_PUBLISH)
async def rollback(request, agent_id: UUID, payload: RollbackIn):
    """Publish an old version's config as a new version, through the gate."""

    agent = await _agent(request, agent_id)
    try:
        new_version = await studio.create_rollback_version(
            voice_agent=agent, version_ref=payload.version
        )
        try:
            await suites.enforce_gate(
                voice_agent=agent,
                version=new_version,
                acknowledgement=payload.acknowledgement,
            )
        except KoraError:
            await studio.discard_version(version=new_version)
            raise
        published = await publish_voice_agent_version(
            version=new_version, actor=request.auth
        )
    except KoraError as exc:
        return _error(exc)
    logger.info(
        "studio.rollback",
        extra={"voice_agent_id": str(agent.id), "version": published.version},
    )
    return _version(published)


class LintIn(Schema):
    config: dict


@router.post("/{agent_id}/lint", response=dict)
@require_permission(Permission.VOICE_AGENTS_READ)
async def lint(request, agent_id: UUID, payload: LintIn):
    agent = await _agent(request, agent_id)
    return {
        "items": await studio.lint_for_agent(voice_agent=agent, config=payload.config)
    }


# ---------------------------------------------------------------------------
# S31: suite scenarios, runs, gate
# ---------------------------------------------------------------------------


class Assertions(Schema):
    outcome: Literal["resolved", "handoff"] | None = None
    must_call: list[str] = Field(default_factory=list)
    must_not_call: list[str] = Field(default_factory=list)
    idv_state: Literal["verified", "not_verified"] | None = None
    max_turns: int | None = Field(default=None, ge=1, le=10)
    banned_phrases: list[str] = Field(default_factory=list)


class ScenarioIn(Schema):
    name: str | None = Field(default=None, max_length=120)
    persona: str | None = Field(default=None, max_length=2000)
    goal: str | None = Field(default=None, max_length=2000)
    opening: str | None = Field(default=None, max_length=2000)
    script: list[str] | None = None
    assertions: Assertions | None = None
    critical: bool | None = None
    judge_enabled: bool | None = None
    template: str | None = None


class ScenarioOut(Schema):
    id: UUID
    name: str
    persona: str
    goal: str
    opening: str
    script: list
    assertions: dict
    critical: bool
    judge_enabled: bool
    source: str
    source_interaction_id: UUID | None = None
    created_at: datetime


def _scenario_data(payload: ScenarioIn) -> dict:
    data = payload.dict(exclude_unset=True)
    if payload.assertions is not None:
        data["assertions"] = payload.assertions.dict(exclude_none=True)
    return data


@router.get("/{agent_id}/suite/templates", response=list[dict])
@require_permission(Permission.VOICE_AGENTS_READ)
async def suite_templates(request, agent_id: UUID):
    await _agent(request, agent_id)
    return suites.TEMPLATES


@router.get("/{agent_id}/suite/scenarios", response=list[ScenarioOut])
@require_permission(Permission.VOICE_AGENTS_READ)
async def list_suite_scenarios(request, agent_id: UUID):
    agent = await _agent(request, agent_id)
    return await suites.list_scenarios(voice_agent=agent)


@router.post("/{agent_id}/suite/scenarios", response={201: ScenarioOut})
@require_permission(Permission.VOICE_AGENTS_EDIT)
async def create_suite_scenario(request, agent_id: UUID, payload: ScenarioIn):
    agent = await _agent(request, agent_id)
    try:
        row = await suites.create_scenario(
            voice_agent=agent, data=_scenario_data(payload), actor_id=_actor_id(request)
        )
    except KoraError as exc:
        return _error(exc)
    return 201, row


class DeriveIn(Schema):
    interaction_id: UUID
    name: str = Field(default="", max_length=120)


@router.post("/{agent_id}/suite/scenarios/derive", response={201: ScenarioOut})
@require_permission(Permission.VOICE_AGENTS_EDIT)
async def derive_suite_scenario(request, agent_id: UUID, payload: DeriveIn):
    """ "Add to test suite" from a conversation, PII-masked (INS-34, STUDIO-51)."""

    agent = await _agent(request, agent_id)
    try:
        row = await suites.derive_scenario(
            voice_agent=agent,
            interaction_id=payload.interaction_id,
            name=payload.name,
            actor_id=_actor_id(request),
        )
    except KoraError as exc:
        return _error(exc)
    return 201, row


@router.patch("/{agent_id}/suite/scenarios/{scenario_id}", response=ScenarioOut)
@require_permission(Permission.VOICE_AGENTS_EDIT)
async def update_suite_scenario(
    request, agent_id: UUID, scenario_id: UUID, payload: ScenarioIn
):
    agent = await _agent(request, agent_id)
    try:
        return await suites.update_scenario(
            voice_agent=agent, scenario_id=scenario_id, data=_scenario_data(payload)
        )
    except KoraError as exc:
        return _error(exc)


@router.delete("/{agent_id}/suite/scenarios/{scenario_id}", response={204: None})
@require_permission(Permission.VOICE_AGENTS_EDIT)
async def delete_suite_scenario(request, agent_id: UUID, scenario_id: UUID):
    agent = await _agent(request, agent_id)
    try:
        await suites.delete_scenario(voice_agent=agent, scenario_id=scenario_id)
    except KoraError as exc:
        return _error(exc)
    return 204, None


@router.get("/{agent_id}/suite/usage", response=dict)
@require_permission(Permission.VOICE_AGENTS_READ)
async def suite_usage(request, agent_id: UUID, mode: str = "text"):
    agent = await _agent(request, agent_id)
    return await suites.usage_quote(voice_agent=agent, mode=mode)


class SuiteRunIn(Schema):
    mode: Literal["text", "audio"] = "text"


@router.post("/{agent_id}/suite-runs", response={202: dict})
@require_permission(Permission.VOICE_AGENTS_EDIT)
async def start_suite_run(request, agent_id: UUID, payload: SuiteRunIn):
    agent = await _agent(request, agent_id)
    try:
        run = await suites.start_suite_run(
            voice_agent=agent, mode=payload.mode, actor_id=_actor_id(request)
        )
    except KoraError as exc:
        return _error(exc)
    await suites.publish_run_frame(run.id)
    return 202, {"id": str(run.id), "status": run.status, "total": run.total}


@router.get("/{agent_id}/suite-runs", response=list[dict])
@require_permission(Permission.VOICE_AGENTS_READ)
async def list_suite_runs(request, agent_id: UUID, limit: int = 10):
    from apps.voice_agents.models import SuiteRun

    agent = await _agent(request, agent_id)
    rows = (
        SuiteRun.objects.filter(voice_agent=agent)
        .select_related("voice_agent_version")
        .order_by("-created_at")[: max(1, min(limit, 50))]
    )
    return [
        {
            "id": str(r.id),
            "version": r.voice_agent_version.version,
            "config_hash": r.config_hash,
            "mode": r.mode,
            "status": r.status,
            "total": r.total,
            "completed": r.completed,
            "passed": r.passed,
            "failed": r.failed,
            "critical_failed": r.critical_failed,
            "credits_charged": r.credits_charged,
            "created_at": r.created_at,
        }
        async for r in rows
    ]


@router.get("/{agent_id}/publish-gate", response=dict)
@require_permission(Permission.VOICE_AGENTS_READ)
async def publish_gate(
    request, agent_id: UUID, version: str = "draft", acknowledgement: str = ""
):
    """What the publish modal shows before Confirm (STUDIO-33/43)."""

    from asgiref.sync import sync_to_async

    agent = await _agent(request, agent_id)
    try:
        target = await sync_to_async(studio.resolve_version_ref)(agent, version)
    except KoraError as exc:
        return _error(exc)
    gate = await suites.evaluate_gate(
        voice_agent=agent, version=target, acknowledgement=acknowledgement
    )
    live = (
        await VoiceAgentVersion.objects.filter(pk=agent.active_version_id).afirst()
        if agent.active_version_id
        else None
    )
    gate["diff"] = studio.diff_configs(live.config if live else {}, target.config)
    gate["usage"] = await suites.usage_quote(voice_agent=agent)
    gate["numbers"] = await sync_to_async(studio.bound_numbers)(agent)
    return gate


class SuiteSettingsIn(Schema):
    publish_requires_all_pass: bool


@suite_router.get("/agents", response=list[dict])
@require_permission(Permission.VOICE_AGENTS_READ)
async def agents_overview(request):
    """STUDIO-01 list columns that need studio data (draft, channels, suite)."""

    return await studio.agents_overview(organisation_id=request.auth.organisation_id)


@suite_router.get("/settings", response=dict)
@require_permission(Permission.VOICE_AGENTS_READ)
async def get_suite_settings(request):
    from apps.organisations.models import Organisation

    org = await Organisation.objects.aget(pk=request.auth.organisation_id)
    return {"publish_requires_all_pass": suites.requires_all_pass(org)}


@suite_router.put("/settings", response=dict)
@require_permission(Permission.ORGANISATIONS_MANAGE)
async def put_suite_settings(request, payload: SuiteSettingsIn):
    from apps.organisations.models import Organisation

    org = await Organisation.objects.aget(pk=request.auth.organisation_id)
    org.metadata = {
        **(org.metadata or {}),
        "publish_requires_all_pass": payload.publish_requires_all_pass,
    }
    await org.asave(update_fields=["metadata", "updated_at"])
    return {"publish_requires_all_pass": payload.publish_requires_all_pass}


@suite_router.get("/runs/{run_id}", response=dict)
@require_permission(Permission.VOICE_AGENTS_READ)
async def get_suite_run(request, run_id: UUID):
    try:
        run = await suites.get_run(
            organisation_id=request.auth.organisation_id, run_id=run_id
        )
    except KoraError as exc:
        raise HttpError(exc.http_status, exc.message) from exc
    return await suites.run_detail(run)

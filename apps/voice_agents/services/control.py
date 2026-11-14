"""HTTP operations for voice-agent configuration and worker sessions."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from django.http import Http404
from ninja.errors import HttpError

from apps.common.base_service import BaseService
from apps.contact_centres.repositories.contact_centre import contact_centre_repository
from apps.voice_agents.repositories.voice_agent import (
    voice_agent_repository,
    voice_agent_version_repository,
    voice_session_repository,
)
from apps.voice_agents.services import sessions
from apps.voice_agents.tools import execute_voice_tool


async def _hydrate_agent_read(agent):
    """Attach latest draft/active version fields for VoiceAgentRead."""

    version = await voice_agent_version_repository.latest_for_agent(agent)
    agent.latest_version_id = version.id if version is not None else None
    agent.latest_config = dict(version.config or {}) if version is not None else None
    return agent


async def list_agents(*, organisation_id):
    return [
        await _hydrate_agent_read(agent)
        for agent in await voice_agent_repository.for_organisation(organisation_id)
    ]


async def owned_agent(*, organisation_id, agent_id):
    agent = await voice_agent_repository.in_organisation(
        organisation_id=organisation_id, agent_id=agent_id
    )
    if agent is None:
        raise Http404
    return await _hydrate_agent_read(agent)


async def create_agent(*, organisation_id, payload):
    centre = await contact_centre_repository.afilter_first(
        related_objects=["organisation"],
        organisation_id=organisation_id,
        id=payload.contact_centre_id,
    )
    if centre is None:
        raise Http404
    return await _hydrate_agent_read(
        await sessions.create_voice_agent(
            organisation=centre.organisation,
            contact_centre=centre,
            name=payload.name,
        )
    )


async def create_version(*, organisation_id, agent_id, payload):
    agent = await owned_agent(organisation_id=organisation_id, agent_id=agent_id)
    return await sessions.create_voice_agent_version(
        voice_agent=agent, config=payload.config
    )


async def publish_version(*, organisation_id, agent_id, version_id, actor):
    agent = await owned_agent(organisation_id=organisation_id, agent_id=agent_id)
    if version_id is not None:
        version = await voice_agent_version_repository.for_agent(agent, version_id)
        if version is None:
            raise Http404
    else:
        version = await voice_agent_version_repository.for_agent(agent)
        if version is None:
            raise HttpError(400, "No draft version to publish.")
    return await sessions.publish_voice_agent_version(version=version, actor=actor)


async def load_session(*, voice_session_id: UUID, principal):
    session = await voice_session_repository.by_id(voice_session_id)
    if session is None:
        raise HttpError(404, "Unknown voice session.")
    if (
        principal is not None
        and principal.session_id is not None
        and str(principal.session_id) != str(session.id)
    ):
        raise HttpError(403, "Credential is not bound to this session.")
    return session


async def issue_credentials(*, payload, principal):
    return await sessions.issue_session_worker_credential(
        session_id=payload.voice_session_id,
        room_name=payload.room_name or "",
        principal=principal,
    )


async def initialize_session(*, payload):
    session = await sessions.initialize_voice_session(
        provider_connection_id=payload.provider_connection_id,
        provider_call_id=payload.provider_call_id,
        room_name=payload.room_name,
        language=payload.language,
        voice_agent_version_id=(
            str(payload.voice_agent_version_id)
            if getattr(payload, "voice_agent_version_id", None)
            else None
        ),
        voice_agent_id=(
            str(payload.voice_agent_id)
            if getattr(payload, "voice_agent_id", None)
            else None
        ),
        simulation=bool(getattr(payload, "simulation", False)),
    )
    return session


async def start_simulation(*, organisation_id, agent_id, payload, actor):
    agent = await owned_agent(organisation_id=organisation_id, agent_id=agent_id)
    identity = (
        getattr(actor, "email", None) or getattr(actor, "user_id", None) or "designer"
    )
    return await sessions.start_simulation_session(
        voice_agent=agent,
        version_id=payload.version_id if payload else None,
        actor_identity=str(identity),
    )


async def end_simulation(*, organisation_id, agent_id, payload):
    """End a designer browser test call by provider_call_id (idempotent)."""

    from apps.common.exceptions import NotFoundError
    from apps.interactions.models import Interaction
    from apps.voice_agents.models import VoiceSession

    await owned_agent(organisation_id=organisation_id, agent_id=agent_id)
    call_id = (payload.provider_call_id or "").strip()
    if not call_id:
        raise NotFoundError("Simulation session not found.")

    interaction = await (
        Interaction.objects.filter(
            organisation_id=organisation_id,
            provider_call_id=call_id,
        )
        .order_by("-created_at")
        .afirst()
    )
    if interaction is None:
        # Worker may not have initialized yet; treat as already cleared.
        return {
            "status": "not_found",
            "voice_session_id": None,
            "interaction_id": None,
        }

    session = await (
        VoiceSession.objects.filter(interaction=interaction)
        .order_by("-created_at")
        .afirst()
    )
    if session is None:
        return {
            "status": "not_found",
            "voice_session_id": None,
            "interaction_id": interaction.id,
        }

    ended = await sessions.end_voice_session(
        session=session,
        reason=(payload.reason or "designer_ended")[:120],
    )
    return {
        "status": ended.status,
        "voice_session_id": ended.id,
        "interaction_id": interaction.id,
    }


async def run_chat_test(*, organisation_id, agent_id, payload):
    from apps.voice_agents.services.chat_test import run_chat_test as _run

    agent = await owned_agent(organisation_id=organisation_id, agent_id=agent_id)
    return await _run(
        voice_agent=agent,
        message=payload.message,
        thread_id=payload.thread_id,
        version_id=payload.version_id,
    )


async def list_scenarios(*, organisation_id, agent_id):
    from apps.voice_agents.services.cloud_simulations import list_scenario_groups

    agent = await owned_agent(organisation_id=organisation_id, agent_id=agent_id)
    return await list_scenario_groups(voice_agent=agent)


async def create_scenario(*, organisation_id, agent_id, payload):
    from apps.voice_agents.services.cloud_simulations import create_scenario_group

    agent = await owned_agent(organisation_id=organisation_id, agent_id=agent_id)
    return await create_scenario_group(
        voice_agent=agent, name=payload.name, scenarios=payload.scenarios
    )


async def start_cloud_run(*, organisation_id, agent_id, payload, actor):
    from apps.voice_agents.services.cloud_simulations import start_cloud_simulation_run

    agent = await owned_agent(organisation_id=organisation_id, agent_id=agent_id)
    return await start_cloud_simulation_run(
        voice_agent=agent,
        version_id=payload.version_id,
        scenario_group_id=payload.scenario_group_id,
        mode=payload.mode,
        samples=payload.samples,
        idempotency_key=payload.idempotency_key,
        actor_id=getattr(actor, "user_id", None),
    )


async def get_cloud_run(*, organisation_id, run_id):
    from apps.voice_agents.services.cloud_simulations import get_cloud_simulation_run

    return await get_cloud_simulation_run(
        organisation_id=organisation_id, run_id=run_id
    )


async def publish_checklist(*, organisation_id, agent_id, payload):
    from apps.voice_agents.services.checklist import evaluate_publish_checklist

    agent = await owned_agent(organisation_id=organisation_id, agent_id=agent_id)
    return await evaluate_publish_checklist(
        name=agent.name,
        config=payload.config,
        organisation_id=organisation_id,
    )


async def refine_agent_prompt(*, organisation_id, agent_id, payload):
    from apps.voice_agents.services.refine import refine_prompt

    await owned_agent(organisation_id=organisation_id, agent_id=agent_id)
    return await refine_prompt(
        current_prompt=payload.current_prompt,
        instruction=payload.instruction,
    )


async def derive_scenario(*, organisation_id, agent_id, payload):
    from apps.voice_agents.services.scenarios_ops import derive_scenario_from_session

    agent = await owned_agent(organisation_id=organisation_id, agent_id=agent_id)
    return await derive_scenario_from_session(
        voice_agent=agent,
        interaction_id=payload.interaction_id,
        name=payload.name,
    )


async def export_scenarios(*, organisation_id, agent_id):
    from apps.voice_agents.services.scenarios_ops import export_scenarios_yaml

    agent = await owned_agent(organisation_id=organisation_id, agent_id=agent_id)
    return {"yaml": await export_scenarios_yaml(voice_agent=agent)}


async def run_tool(*, session, tool_name: str, idempotency_key: str, payload: dict):
    return await execute_voice_tool(
        session=session,
        tool_name=tool_name,
        idempotency_key=idempotency_key,
        payload=payload,
    )


async def record_event(*, session, payload):
    await sessions.record_voice_session_event(
        session=session,
        event_type=payload.event_type,
        source_event_id=payload.source_event_id,
        occurred_at=payload.occurred_at,
        payload=payload.payload,
    )
    return {"status": "recorded"}


async def end_session(*, session, reason: str):
    return await sessions.end_voice_session(session=session, reason=reason)


class _Call(BaseService):
    def __init__(self, fn, /, **fields: Any):
        self.fn = fn
        self.fields = fields

    async def process(self, *args: Any, **kwargs: Any):
        return await self.fn(**self.fields)


class ListVoiceAgentsService(_Call):
    def __init__(self, **fields: Any):
        super().__init__(list_agents, **fields)


class GetVoiceAgentService(_Call):
    def __init__(self, **fields: Any):
        super().__init__(owned_agent, **fields)


class CreateVoiceAgentService(_Call):
    def __init__(self, **fields: Any):
        super().__init__(create_agent, **fields)


class CreateVoiceAgentVersionService(_Call):
    def __init__(self, **fields: Any):
        super().__init__(create_version, **fields)


class PublishVoiceAgentService(_Call):
    def __init__(self, **fields: Any):
        super().__init__(publish_version, **fields)


class StartSimulationSessionService(_Call):
    def __init__(self, **fields: Any):
        super().__init__(start_simulation, **fields)


class EndSimulationSessionService(_Call):
    def __init__(self, **fields: Any):
        super().__init__(end_simulation, **fields)


class ChatTestService(_Call):
    def __init__(self, **fields: Any):
        super().__init__(run_chat_test, **fields)


class ListScenarioGroupsService(_Call):
    def __init__(self, **fields: Any):
        super().__init__(list_scenarios, **fields)


class CreateScenarioGroupService(_Call):
    def __init__(self, **fields: Any):
        super().__init__(create_scenario, **fields)


class StartCloudSimulationRunService(_Call):
    def __init__(self, **fields: Any):
        super().__init__(start_cloud_run, **fields)


class GetCloudSimulationRunService(_Call):
    def __init__(self, **fields: Any):
        super().__init__(get_cloud_run, **fields)


class PublishChecklistService(_Call):
    def __init__(self, **fields: Any):
        super().__init__(publish_checklist, **fields)


class RefinePromptService(_Call):
    def __init__(self, **fields: Any):
        super().__init__(refine_agent_prompt, **fields)


class DeriveScenarioService(_Call):
    def __init__(self, **fields: Any):
        super().__init__(derive_scenario, **fields)


class ExportScenariosService(_Call):
    def __init__(self, **fields: Any):
        super().__init__(export_scenarios, **fields)


class LoadVoiceSessionService(_Call):
    def __init__(self, **fields: Any):
        super().__init__(load_session, **fields)


class IssueSessionCredentialService(_Call):
    def __init__(self, **fields: Any):
        super().__init__(issue_credentials, **fields)


class InitializeVoiceSessionService(_Call):
    def __init__(self, **fields: Any):
        super().__init__(initialize_session, **fields)


class RunVoiceToolService(_Call):
    def __init__(self, **fields: Any):
        super().__init__(run_tool, **fields)


class RecordVoiceSessionEventService(_Call):
    def __init__(self, **fields: Any):
        super().__init__(record_event, **fields)


class EndVoiceSessionService(_Call):
    def __init__(self, **fields: Any):
        super().__init__(end_session, **fields)

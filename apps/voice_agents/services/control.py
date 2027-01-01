"""HTTP operations for voice-agent configuration and worker sessions."""

from typing import Any
from uuid import UUID

from django.http import Http404
from ninja.errors import HttpError

from apps.common.base_service import BaseService
from apps.contact_centres.repositories.contact_centre import contact_centre_repository
from apps.voice_agents.models import VoiceSession
from apps.voice_agents.repositories.voice_agent import (
    voice_agent_repository,
    voice_agent_version_repository,
    voice_session_repository,
)
from apps.voice_agents.schemas import PublicVoiceAgentRead
from apps.voice_agents.services.sessions import facade as sessions
from apps.voice_agents.services.sessions.identity_methods import apply_identity_choice
from apps.voice_agents.tools import execute_voice_tool


async def _hydrate_agent_read(agent):
    """Attach latest draft/active version fields for VoiceAgentRead."""

    version = await voice_agent_version_repository.latest_for_agent(agent)
    return _with_latest(agent, version)


def _with_latest(agent, version):
    agent.latest_version_id = version.id if version is not None else None
    agent.latest_config = dict(version.config or {}) if version is not None else None
    return agent


class GetVoiceAgentService(BaseService):
    def __init__(self, *, organisation_id, agent_id):
        self.organisation_id = organisation_id
        self.agent_id = agent_id

    async def process(self, *args: Any, **kwargs: Any):
        agent = await voice_agent_repository.in_organisation(
            organisation_id=self.organisation_id, agent_id=self.agent_id
        )
        if agent is None:
            raise Http404

        return await _hydrate_agent_read(agent)


class ListVoiceAgentsService(BaseService):
    def __init__(self, *, organisation_id):
        self.organisation_id = organisation_id

    async def process(self, *args: Any, **kwargs: Any):
        agents = await voice_agent_repository.for_organisation(self.organisation_id)
        latest = await voice_agent_version_repository.latest_for_agents(agents)
        return [_with_latest(agent, latest[agent.id]) for agent in agents]


def _public_read(agent) -> dict[str, Any]:
    live = agent.active_version
    return PublicVoiceAgentRead(
        id=agent.id,
        name=agent.name,
        status=agent.status,
        live_version=live.version if live else None,
    ).dict()


class ListPublicVoiceAgentsService(BaseService):
    """The workspace's agents as an API key sees them."""

    def __init__(self, *, organisation_id):
        self.organisation_id = organisation_id

    async def process(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        agents = await voice_agent_repository.for_organisation(self.organisation_id)
        return [_public_read(agent) for agent in agents]


class GetPublicVoiceAgentService(BaseService):
    def __init__(self, *, organisation_id, agent_id):
        self.organisation_id = organisation_id
        self.agent_id = agent_id

    async def process(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        agent = await voice_agent_repository.in_organisation(
            organisation_id=self.organisation_id, agent_id=self.agent_id
        )
        if agent is None:
            raise Http404

        return _public_read(agent)


class CreateVoiceAgentService(BaseService):
    def __init__(self, *, organisation_id, payload):
        self.organisation_id = organisation_id
        self.payload = payload

    async def process(self, *args: Any, **kwargs: Any):
        centre = await contact_centre_repository.afilter_first(
            related_objects=["organisation"],
            organisation_id=self.organisation_id,
            id=self.payload.contact_centre_id,
        )
        if centre is None:
            raise Http404

        from apps.activation.services.starts import Via, record_start

        agent = await sessions.create_voice_agent(
            organisation=centre.organisation,
            contact_centre=centre,
            name=self.payload.name,
        )

        await record_start(
            organisation_id=self.organisation_id,
            voice_agent_id=agent.id,
            key="blank",
            via=Via.API,
        )

        return await _hydrate_agent_read(agent)


class CreateVoiceAgentVersionService(BaseService):
    def __init__(self, *, organisation_id, agent_id, payload):
        self.organisation_id = organisation_id
        self.agent_id = agent_id
        self.payload = payload

    async def process(self, *args: Any, **kwargs: Any):
        agent = await GetVoiceAgentService(
            organisation_id=self.organisation_id, agent_id=self.agent_id
        ).process()
        return await sessions.create_voice_agent_version(
            voice_agent=agent, config=self.payload.config
        )


class PublishVoiceAgentService(BaseService):
    def __init__(
        self, *, organisation_id, agent_id, version_id, actor, acknowledgement=""
    ):
        self.organisation_id = organisation_id
        self.agent_id = agent_id
        self.version_id = version_id
        self.actor = actor
        self.acknowledgement = acknowledgement

    async def process(self, *args: Any, **kwargs: Any):
        agent = await GetVoiceAgentService(
            organisation_id=self.organisation_id, agent_id=self.agent_id
        ).process()

        if self.version_id is not None:
            version = await voice_agent_version_repository.for_agent(
                agent, self.version_id
            )
            if version is None:
                raise Http404
        else:
            version = await voice_agent_version_repository.for_agent(agent)
            if version is None:
                raise HttpError(400, "No draft version to publish.")

        from apps.activation.services.templates import unconfirmed_mock_tools
        from apps.common.exceptions import InvalidTransitionError

        mocks = await unconfirmed_mock_tools(agent.id, version.config or {})
        if mocks:
            raise InvalidTransitionError(
                "This agent uses mock-data tools "
                f"({', '.join(mocks)}). Replace or confirm them before publishing.",
                mock_tools=mocks,
            )

        if version.status != version.Status.PUBLISHED:
            from apps.voice_agents.services.testing.suites import enforce_gate

            await enforce_gate(
                voice_agent=agent, version=version, acknowledgement=self.acknowledgement
            )

        return await sessions.publish_voice_agent_version(
            version=version, actor=self.actor
        )


class LoadVoiceSessionService(BaseService):
    def __init__(self, *, voice_session_id: UUID, principal):
        self.voice_session_id = voice_session_id
        self.principal = principal

    async def process(self, *args: Any, **kwargs: Any):
        session = await voice_session_repository.by_id(self.voice_session_id)
        if session is None:
            raise HttpError(404, "Unknown voice session.")

        if (
            self.principal is not None
            and self.principal.session_id is not None
            and str(self.principal.session_id) != str(session.id)
        ):
            raise HttpError(403, "Credential is not bound to this session.")

        return session


class IssueSessionCredentialService(BaseService):
    def __init__(self, *, payload, principal):
        self.payload = payload
        self.principal = principal

    async def process(self, *args: Any, **kwargs: Any):
        return await sessions.issue_session_worker_credential(
            session_id=self.payload.voice_session_id,
            room_name=self.payload.room_name or "",
            principal=self.principal,
        )


class InitializeVoiceSessionService(BaseService):
    def __init__(self, *, payload):
        self.payload = payload

    async def process(self, *args: Any, **kwargs: Any) -> VoiceSession:
        # Every kind of call starts here, whoever opened its session.
        return await apply_identity_choice(await self._open())

    async def _open(self) -> VoiceSession:
        payload = self.payload
        if getattr(payload, "outbound", None) is not None:
            from apps.voice_agents.services.sessions.outbound import (
                initialize_outbound_session,
            )

            return await initialize_outbound_session(
                attempt_id=payload.outbound.attempt_id,
                channel_connection_id=payload.outbound.channel_connection_id,
                to_number=payload.outbound.phone_number,
                provider_call_id=payload.provider_call_id,
                room_name=payload.room_name,
                voice_agent_version_id=(
                    str(payload.voice_agent_version_id)
                    if payload.voice_agent_version_id
                    else None
                ),
            )

        if getattr(payload, "sip", None) is not None:
            from apps.voice_agents.services.sessions.sip import initialize_sip_session

            return await initialize_sip_session(
                room_name=payload.room_name,
                call_id=payload.sip.call_id,
                trunk_id=payload.sip.trunk_id,
                trunk_phone_number=payload.sip.trunk_phone_number,
                from_number=payload.sip.from_number,
            )

        return await sessions.initialize_voice_session(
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
            caller_number=getattr(payload, "caller_number", "") or "",
        )


class StartSimulationSessionService(BaseService):
    def __init__(self, *, organisation_id, agent_id, payload, actor):
        self.organisation_id = organisation_id
        self.agent_id = agent_id
        self.payload = payload
        self.actor = actor

    async def process(self, *args: Any, **kwargs: Any):
        agent = await GetVoiceAgentService(
            organisation_id=self.organisation_id, agent_id=self.agent_id
        ).process()

        identity = (
            getattr(self.actor, "email", None)
            or getattr(self.actor, "user_id", None)
            or "designer"
        )

        started = await sessions.start_simulation_session(
            voice_agent=agent,
            version_id=self.payload.version_id if self.payload else None,
            actor_identity=str(identity),
            caller_number=self.payload.caller_number if self.payload else "",
        )

        from apps.activation.services.onboarding import mark_first_test

        await mark_first_test(self.organisation_id)

        return started


class EndSimulationSessionService(BaseService):
    def __init__(self, *, organisation_id, agent_id, payload):
        self.organisation_id = organisation_id
        self.agent_id = agent_id
        self.payload = payload

    async def process(self, *args: Any, **kwargs: Any):
        """End a designer browser test call by provider_call_id (idempotent)."""

        from apps.common.exceptions import NotFoundError
        from apps.interactions.models import Interaction

        await GetVoiceAgentService(
            organisation_id=self.organisation_id, agent_id=self.agent_id
        ).process()
        call_id = (self.payload.provider_call_id or "").strip()
        if not call_id:
            raise NotFoundError("Simulation session not found.")

        interaction = await (
            Interaction.objects.filter(
                organisation_id=self.organisation_id,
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
            reason=(self.payload.reason or "designer_ended")[:120],
        )
        return {
            "status": ended.status,
            "voice_session_id": ended.id,
            "interaction_id": interaction.id,
        }


class ChatTestService(BaseService):
    def __init__(self, *, organisation_id, agent_id, payload, files=None):
        self.organisation_id = organisation_id
        self.agent_id = agent_id
        self.payload = payload
        self.files = files

    async def process(self, *args: Any, **kwargs: Any):
        from apps.voice_agents.services.testing.chat_test import run_chat_test

        agent = await GetVoiceAgentService(
            organisation_id=self.organisation_id, agent_id=self.agent_id
        ).process()
        result = await run_chat_test(
            voice_agent=agent,
            message=self.payload.message,
            thread_id=self.payload.thread_id,
            version_id=self.payload.version_id,
            caller_number=self.payload.caller_number,
            details=self.payload.details,
            files=self.files,
        )

        from apps.activation.services.onboarding import mark_first_test

        await mark_first_test(self.organisation_id)

        return result


class ListScenarioGroupsService(BaseService):
    def __init__(self, *, organisation_id, agent_id):
        self.organisation_id = organisation_id
        self.agent_id = agent_id

    async def process(self, *args: Any, **kwargs: Any):
        from apps.voice_agents.services.testing.scenarios import list_scenario_groups

        agent = await GetVoiceAgentService(
            organisation_id=self.organisation_id, agent_id=self.agent_id
        ).process()
        return await list_scenario_groups(voice_agent=agent)


class CreateScenarioGroupService(BaseService):
    def __init__(self, *, organisation_id, agent_id, payload):
        self.organisation_id = organisation_id
        self.agent_id = agent_id
        self.payload = payload

    async def process(self, *args: Any, **kwargs: Any):
        from apps.voice_agents.services.testing.scenarios import acreate_scenario_group

        agent = await GetVoiceAgentService(
            organisation_id=self.organisation_id, agent_id=self.agent_id
        ).process()
        return await acreate_scenario_group(
            voice_agent=agent, name=self.payload.name, scenarios=self.payload.scenarios
        )


class PublishChecklistService(BaseService):
    def __init__(self, *, organisation_id, agent_id, payload):
        self.organisation_id = organisation_id
        self.agent_id = agent_id
        self.payload = payload

    async def process(self, *args: Any, **kwargs: Any):
        from apps.voice_agents.services.studio.checklist import (
            evaluate_publish_checklist,
        )

        agent = await GetVoiceAgentService(
            organisation_id=self.organisation_id, agent_id=self.agent_id
        ).process()
        result = await evaluate_publish_checklist(
            name=agent.name,
            config=self.payload.config,
            organisation_id=self.organisation_id,
        )

        # ACT-12: a template's mock tools block publishing until replaced or confirmed.
        from apps.activation.services.templates import unconfirmed_mock_tools

        mocks = await unconfirmed_mock_tools(agent.id, self.payload.config)
        if mocks:
            result["required"].append(
                {
                    "key": "mock_tools",
                    "ok": False,
                    "label": f"Replace or confirm mock-data tools: {', '.join(mocks)}",
                }
            )
            result["ready"] = False

        return result


class RefinePromptService(BaseService):
    def __init__(self, *, organisation_id, agent_id, payload):
        self.organisation_id = organisation_id
        self.agent_id = agent_id
        self.payload = payload

    async def process(self, *args: Any, **kwargs: Any):
        from apps.voice_agents.services.studio.refine import refine_prompt

        await GetVoiceAgentService(
            organisation_id=self.organisation_id, agent_id=self.agent_id
        ).process()

        return await refine_prompt(
            current_prompt=self.payload.current_prompt,
            instruction=self.payload.instruction,
            passage=self.payload.passage,
            enabled_tools=self.payload.enabled_tools,
        )


class DeriveScenarioService(BaseService):
    def __init__(self, *, organisation_id, agent_id, payload):
        self.organisation_id = organisation_id
        self.agent_id = agent_id
        self.payload = payload

    async def process(self, *args: Any, **kwargs: Any):
        from apps.voice_agents.services.testing.scenarios import (
            derive_scenario_from_session,
        )

        agent = await GetVoiceAgentService(
            organisation_id=self.organisation_id, agent_id=self.agent_id
        ).process()
        return await derive_scenario_from_session(
            voice_agent=agent,
            interaction_id=self.payload.interaction_id,
            name=self.payload.name,
        )


class ExportScenariosService(BaseService):
    def __init__(self, *, organisation_id, agent_id):
        self.organisation_id = organisation_id
        self.agent_id = agent_id

    async def process(self, *args: Any, **kwargs: Any):
        from apps.voice_agents.services.testing.scenarios import export_scenarios_yaml

        agent = await GetVoiceAgentService(
            organisation_id=self.organisation_id, agent_id=self.agent_id
        ).process()
        return {"yaml": await export_scenarios_yaml(voice_agent=agent)}


class RunVoiceToolService(BaseService):
    def __init__(self, *, session, tool_name: str, idempotency_key: str, payload: dict):
        self.session = session
        self.tool_name = tool_name
        self.idempotency_key = idempotency_key
        self.payload = payload

    async def process(self, *args: Any, **kwargs: Any):
        return await execute_voice_tool(
            session=self.session,
            tool_name=self.tool_name,
            idempotency_key=self.idempotency_key,
            payload=self.payload,
        )


class RecordVoiceSessionEventService(BaseService):
    def __init__(self, *, session, payload):
        self.session = session
        self.payload = payload

    async def process(self, *args: Any, **kwargs: Any):
        await sessions.record_voice_session_event(
            session=self.session,
            event_type=self.payload.event_type,
            source_event_id=self.payload.source_event_id,
            occurred_at=self.payload.occurred_at,
            payload=self.payload.payload,
        )
        return {"status": "recorded"}


class RecordLiveLineService(BaseService):
    """A line said on a call in progress: kept for 15 minutes and sent to
    whoever watches the call (ASK-CI-40). Never stored as an event; the
    transcript is written once the call ends."""

    def __init__(self, *, session, payload):
        self.session = session
        self.payload = payload

    async def process(self, *args: Any, **kwargs: Any):
        from apps.assistant.live.lines import record_line
        from apps.interactions.models import Interaction

        started_at = (
            await Interaction.objects.filter(id=self.session.interaction_id)
            .values_list("started_at", flat=True)
            .afirst()
        )

        at = None

        if started_at and self.payload.spoken_at:
            at = max(self.payload.spoken_at - started_at.timestamp(), 0.0)

        await record_line(
            interaction_id=self.session.interaction_id,
            role=self.payload.role,
            text=self.payload.text,
            at=at,
        )

        return {"status": "sent"}


class EndVoiceSessionService(BaseService):
    """The worker reporting that its job finished."""

    def __init__(self, *, session, reason: str):
        self.session = session
        self.reason = reason

    async def process(self, *args: Any, **kwargs: Any):
        return await sessions.end_worker_leg(session=self.session, reason=self.reason)

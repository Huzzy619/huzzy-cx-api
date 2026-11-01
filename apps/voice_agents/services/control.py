"""HTTP operations for voice-agent configuration and worker sessions."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from asgiref.sync import sync_to_async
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


def list_agents(*, organisation_id):
    return voice_agent_repository.for_organisation(organisation_id)


def owned_agent(*, organisation_id, agent_id):
    agent = voice_agent_repository.in_organisation(
        organisation_id=organisation_id, agent_id=agent_id
    )
    if agent is None:
        raise Http404
    return agent


def create_agent(*, organisation_id, payload):
    centre = contact_centre_repository.filter_first(
        organisation_id=organisation_id, id=payload.contact_centre_id
    )
    if centre is None:
        raise Http404
    return sessions.create_voice_agent(
        organisation=centre.organisation,
        contact_centre=centre,
        name=payload.name,
    )


def create_version(*, organisation_id, agent_id, payload):
    agent = owned_agent(organisation_id=organisation_id, agent_id=agent_id)
    return sessions.create_voice_agent_version(
        voice_agent=agent, config=payload.config
    )


def publish_version(*, organisation_id, agent_id, version_id, actor):
    agent = owned_agent(organisation_id=organisation_id, agent_id=agent_id)
    if version_id is not None:
        version = voice_agent_version_repository.for_agent(agent, version_id)
        if version is None:
            raise Http404
    else:
        version = voice_agent_version_repository.for_agent(agent)
        if version is None:
            raise HttpError(400, "No draft version to publish.")
    return sessions.publish_voice_agent_version(version=version, actor=actor)


def load_session(*, voice_session_id: UUID, principal):
    session = voice_session_repository.by_id(voice_session_id)
    if session is None:
        raise HttpError(404, "Unknown voice session.")
    if (
        principal is not None
        and principal.session_id is not None
        and str(principal.session_id) != str(session.id)
    ):
        raise HttpError(403, "Credential is not bound to this session.")
    return session


def issue_credentials(*, payload, principal):
    return sessions.issue_session_worker_credential(
        session_id=payload.voice_session_id,
        room_name=payload.room_name or "",
        principal=principal,
    )


def initialize_session(*, payload):
    session = sessions.initialize_voice_session(
        provider_connection_id=payload.provider_connection_id,
        provider_call_id=payload.provider_call_id,
        room_name=payload.room_name,
        language=payload.language,
    )
    _ = session.voice_agent_version.config
    return session


def run_tool(*, session, tool_name: str, idempotency_key: str, payload: dict):
    return execute_voice_tool(
        session=session,
        tool_name=tool_name,
        idempotency_key=idempotency_key,
        payload=payload,
    )


def record_event(*, session, payload):
    sessions.record_voice_session_event(
        session=session,
        event_type=payload.event_type,
        source_event_id=payload.source_event_id,
        occurred_at=payload.occurred_at,
        payload=payload.payload,
    )
    return {"status": "recorded"}


def end_session(*, session, reason: str):
    return sessions.end_voice_session(session=session, reason=reason)


class _Call(BaseService):
    def __init__(self, fn, /, **fields: Any):
        self.fn = fn
        self.fields = fields

    async def process(self, *args: Any, **kwargs: Any):
        return await sync_to_async(self.fn)(**self.fields)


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

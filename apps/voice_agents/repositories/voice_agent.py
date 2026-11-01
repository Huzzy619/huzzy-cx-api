from __future__ import annotations

from apps.common.base_repository import BaseRepository
from apps.voice_agents.models import (
    IdentityVerificationAttempt,
    VoiceAgent,
    VoiceAgentVersion,
    VoiceSession,
    VoiceToolInvocation,
)


class VoiceAgentRepository(BaseRepository[VoiceAgent]):
    model = VoiceAgent

    def for_organisation(self, organisation_id) -> list[VoiceAgent]:
        return list(self.filter(organisation_id=organisation_id).order_by("name"))

    def in_organisation(self, *, organisation_id, agent_id):
        return self.filter(
            organisation_id=organisation_id,
            id=agent_id,
            related_objects=["active_version"],
        ).first()


class VoiceAgentVersionRepository(BaseRepository[VoiceAgentVersion]):
    model = VoiceAgentVersion

    def for_agent(self, agent, version_id=None):
        if version_id is not None:
            return self.filter_first(voice_agent=agent, id=version_id)
        return (
            self.filter(voice_agent=agent)
            .exclude(status="published")
            .order_by("-version")
            .first()
        )


class VoiceSessionRepository(BaseRepository[VoiceSession]):
    model = VoiceSession

    def by_id(self, voice_session_id):
        return self.filter(
            id=voice_session_id,
            related_objects=["interaction", "voice_agent_version"],
        ).first()


class IdentityVerificationAttemptRepository(
    BaseRepository[IdentityVerificationAttempt]
):
    model = IdentityVerificationAttempt


class VoiceToolInvocationRepository(BaseRepository[VoiceToolInvocation]):
    model = VoiceToolInvocation


voice_agent_repository = VoiceAgentRepository()
voice_agent_version_repository = VoiceAgentVersionRepository()
voice_session_repository = VoiceSessionRepository()
identity_verification_attempt_repository = IdentityVerificationAttemptRepository()
voice_tool_invocation_repository = VoiceToolInvocationRepository()

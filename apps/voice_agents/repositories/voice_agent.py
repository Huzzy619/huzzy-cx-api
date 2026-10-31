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


class VoiceAgentVersionRepository(BaseRepository[VoiceAgentVersion]):
    model = VoiceAgentVersion


class VoiceSessionRepository(BaseRepository[VoiceSession]):
    model = VoiceSession


class IdentityVerificationAttemptRepository(BaseRepository[IdentityVerificationAttempt]):
    model = IdentityVerificationAttempt


class VoiceToolInvocationRepository(BaseRepository[VoiceToolInvocation]):
    model = VoiceToolInvocation


voice_agent_repository = VoiceAgentRepository()
voice_agent_version_repository = VoiceAgentVersionRepository()
voice_session_repository = VoiceSessionRepository()
identity_verification_attempt_repository = IdentityVerificationAttemptRepository()
voice_tool_invocation_repository = VoiceToolInvocationRepository()

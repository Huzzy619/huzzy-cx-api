"""Database access for voice agents, their versions and voice sessions."""

from apps.common.base_repository import BaseRepository
from apps.voice_agents.models import (
    IdentityVerificationAttempt,
    SuiteRun,
    VoiceAgent,
    VoiceAgentVersion,
    VoiceSession,
    VoiceToolInvocation,
)


class VoiceAgentRepository(BaseRepository[VoiceAgent]):
    model = VoiceAgent

    async def for_organisation(self, organisation_id) -> list[VoiceAgent]:
        return [
            agent
            async for agent in self.filter(
                organisation_id=organisation_id,
                related_objects=["active_version"],
            ).order_by("name")
        ]

    async def in_organisation(self, *, organisation_id, agent_id):
        return await self.filter(
            organisation_id=organisation_id,
            id=agent_id,
            related_objects=["active_version"],
        ).afirst()


class VoiceAgentVersionRepository(BaseRepository[VoiceAgentVersion]):
    model = VoiceAgentVersion

    async def for_agent(self, agent, version_id=None):
        if version_id is not None:
            return await self.filter(voice_agent=agent, id=version_id).afirst()
        return await (
            self.filter(voice_agent=agent)
            .exclude(status="published")
            .order_by("-version")
            .afirst()
        )

    async def latest_for_agent(self, agent):
        """Prefer newest non-archived draft, else active published version."""

        draft = await (
            self.filter(voice_agent=agent, status=VoiceAgentVersion.Status.DRAFT)
            .order_by("-version")
            .afirst()
        )
        if draft is not None:
            return draft

        if agent.active_version_id:
            cached = agent.active_version
            if cached is not None:
                return cached

            return await self.filter(pk=agent.active_version_id).afirst()

        return await (
            self.filter(voice_agent=agent)
            .exclude(status=VoiceAgentVersion.Status.ARCHIVED)
            .order_by("-version")
            .afirst()
        )

    async def latest_for_agents(self, agents) -> dict:
        """``latest_for_agent`` for a list, in at most two queries."""

        latest = {agent.id: agent.active_version for agent in agents}
        # Oldest first, so the newest version of each agent is the one kept.
        drafts = self.filter(
            voice_agent__in=agents, status=VoiceAgentVersion.Status.DRAFT
        ).order_by("version")
        async for version in drafts:
            latest[version.voice_agent_id] = version

        without = [agent for agent in agents if latest[agent.id] is None]
        if without:
            newest = (
                self.filter(voice_agent__in=without)
                .exclude(status=VoiceAgentVersion.Status.ARCHIVED)
                .order_by("version")
            )
            async for version in newest:
                latest[version.voice_agent_id] = version

        return latest


class VoiceSessionRepository(BaseRepository[VoiceSession]):
    model = VoiceSession

    async def by_id(self, voice_session_id):
        return await self.filter(
            id=voice_session_id,
            related_objects=["organisation", "interaction", "voice_agent_version"],
        ).afirst()

    async def abound_to_interaction(self, *, session_id, interaction_id) -> bool:
        return await self.aexists(pk=session_id, interaction_id=interaction_id)


class IdentityVerificationAttemptRepository(
    BaseRepository[IdentityVerificationAttempt]
):
    model = IdentityVerificationAttempt


class VoiceToolInvocationRepository(BaseRepository[VoiceToolInvocation]):
    model = VoiceToolInvocation


class SuiteRunRepository(BaseRepository[SuiteRun]):
    model = SuiteRun

    async def recent_for_agent(self, voice_agent, *, limit: int) -> list[SuiteRun]:
        """Newest first, with the version loaded."""

        qs = self.filter(
            voice_agent=voice_agent, related_objects=["voice_agent_version"]
        ).order_by("-created_at")[:limit]
        return [run async for run in qs]


voice_agent_repository = VoiceAgentRepository()
voice_agent_version_repository = VoiceAgentVersionRepository()
voice_session_repository = VoiceSessionRepository()
identity_verification_attempt_repository = IdentityVerificationAttemptRepository()
voice_tool_invocation_repository = VoiceToolInvocationRepository()
suite_run_repository = SuiteRunRepository()

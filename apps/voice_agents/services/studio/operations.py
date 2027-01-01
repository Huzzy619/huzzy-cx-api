"""Agent Studio HTTP operations: agent lookup, rollback, suite runs, publish gate."""

import logging
from typing import Any

from asgiref.sync import sync_to_async
from django.http import Http404

from apps.common.base_service import BaseService
from apps.common.exceptions import KoraError
from apps.organisations.repositories import organisation_repository
from apps.voice_agents.models import VoiceAgent, VoiceAgentVersion
from apps.voice_agents.repositories import (
    suite_run_repository,
    voice_agent_repository,
    voice_agent_version_repository,
)
from apps.voice_agents.services.sessions.facade import publish_voice_agent_version
from apps.voice_agents.services.studio import drafts as studio
from apps.voice_agents.services.testing import suites

logger = logging.getLogger(__name__)


class GetStudioAgentService(BaseService):
    def __init__(self, *, organisation_id, agent_id):
        self.organisation_id = organisation_id
        self.agent_id = agent_id

    async def process(self, *args: Any, **kwargs: Any) -> VoiceAgent:
        agent = await voice_agent_repository.afilter_first(
            organisation_id=self.organisation_id, id=self.agent_id
        )
        if agent is None:
            raise Http404

        return agent


class RollbackService(BaseService):
    """Publish an old version's config as a new version, through the gate."""

    def __init__(
        self, *, voice_agent: VoiceAgent, version_ref: str, acknowledgement: str, actor
    ):
        self.voice_agent = voice_agent
        self.version_ref = version_ref
        self.acknowledgement = acknowledgement
        self.actor = actor

    async def process(self, *args: Any, **kwargs: Any) -> VoiceAgentVersion:
        agent = self.voice_agent
        new_version = await studio.create_rollback_version(
            voice_agent=agent, version_ref=self.version_ref
        )

        try:
            await suites.enforce_gate(
                voice_agent=agent,
                version=new_version,
                acknowledgement=self.acknowledgement,
            )
        except KoraError:
            await studio.discard_version(version=new_version)
            raise

        published = await publish_voice_agent_version(
            version=new_version, actor=self.actor
        )
        logger.info(
            "studio.rollback",
            extra={"voice_agent_id": str(agent.id), "version": published.version},
        )

        return published


class ListSuiteRunsService(BaseService):
    def __init__(self, *, voice_agent: VoiceAgent, limit: int):
        self.voice_agent = voice_agent
        self.limit = limit

    async def process(self, *args: Any, **kwargs: Any) -> list[dict]:
        rows = await suite_run_repository.recent_for_agent(
            self.voice_agent, limit=max(1, min(self.limit, 50))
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
            for r in rows
        ]


async def resolve_version(agent: VoiceAgent, ref: str) -> VoiceAgentVersion:
    return await sync_to_async(studio.resolve_version_ref)(agent, ref)


class PublishGateService(BaseService):
    """What the publish modal shows before Confirm (STUDIO-33/43)."""

    def __init__(
        self,
        *,
        voice_agent: VoiceAgent,
        target: VoiceAgentVersion,
        acknowledgement: str,
    ):
        self.voice_agent = voice_agent
        self.target = target
        self.acknowledgement = acknowledgement

    async def process(self, *args: Any, **kwargs: Any) -> dict:
        agent, target = self.voice_agent, self.target
        gate = await suites.evaluate_gate(
            voice_agent=agent, version=target, acknowledgement=self.acknowledgement
        )

        live = (
            await voice_agent_version_repository.afilter_first(
                pk=agent.active_version_id
            )
            if agent.active_version_id
            else None
        )

        gate["diff"] = studio.diff_configs(live.config if live else {}, target.config)
        gate["usage"] = await suites.usage_quote(voice_agent=agent)
        gate["numbers"] = await sync_to_async(studio.bound_numbers)(agent)

        return gate


class GetSuiteSettingsService(BaseService):
    def __init__(self, *, organisation_id):
        self.organisation_id = organisation_id

    async def process(self, *args: Any, **kwargs: Any) -> dict:
        org = await organisation_repository.aget(pk=self.organisation_id)
        return {"publish_requires_all_pass": suites.requires_all_pass(org)}


class UpdateSuiteSettingsService(BaseService):
    def __init__(self, *, organisation_id, publish_requires_all_pass: bool):
        self.organisation_id = organisation_id
        self.publish_requires_all_pass = publish_requires_all_pass

    async def process(self, *args: Any, **kwargs: Any) -> dict:
        org = await organisation_repository.aget(pk=self.organisation_id)
        org.metadata = {
            **(org.metadata or {}),
            "publish_requires_all_pass": self.publish_requires_all_pass,
        }
        await org.asave(update_fields=["metadata", "updated_at"])

        return {"publish_requires_all_pass": self.publish_requires_all_pass}

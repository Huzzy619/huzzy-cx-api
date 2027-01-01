"""Put a demo agent live as it is written in the admin.

The call engine needs every agent to belong to a workspace, so these share a
hidden one of ours. It has no people and no queue: nothing in it can ring, and
nobody signs in to it.
"""

import logging
import re
from pathlib import Path
from typing import Any

from asgiref.sync import sync_to_async
from django.conf import settings

from apps.assistant.voices.catalogue import voice_for
from apps.common.base_service import BaseService
from apps.common.db import atomic_core
from apps.common.exceptions import KoraError, ValidationError
from apps.contact_centres.models import ContactCentre
from apps.integrations.models import KnowledgeDocument, KnowledgeSource
from apps.integrations.services.knowledge.ingest import (
    create_source,
    delete_document,
    ingest_document,
)
from apps.organisations.models import Organisation
from apps.public_demo.models import LONGEST_CALL_SECONDS, DemoAgent
from apps.public_demo.repositories.demo import DEMO_WORKSPACE_SLUG
from apps.public_demo.services.safety import VOICE_PROVIDER
from apps.voice_agents.models import VoiceAgent
from apps.voice_agents.provider_catalog import DEFAULT_TTS_MODEL
from apps.voice_agents.services.sessions.facade import (
    create_voice_agent,
    create_voice_agent_version,
    publish_voice_agent_version,
)

logger = logging.getLogger(__name__)

# The parts of the documentation a visitor may ask about, not the developer pages.
DOCS_FOR_VISITORS = ("index.mdx", "concepts/how-kora-works.mdx", "build/**/*.mdx")
DOCS_PREFIX = "Kora docs: "
PLANS_TITLE = "Plans and prices"


class PublishDemoAgentService(BaseService):
    """Safe to repeat: it only changes what differs. Returns what went wrong."""

    def __init__(self, demo_agent: DemoAgent, *, docs: Path | None = None):
        self.agent = demo_agent
        self.docs = docs or settings.BASE_DIR / "docs"
        self.problems: list[str] = []

    async def process(self, *args: Any, **kwargs: Any) -> list[str]:
        organisation, centre = await _hidden_workspace()
        source = await self._source(organisation)
        await self._teach(source)
        await self._go_live(organisation, centre, source)
        await DemoAgent.objects.filter(pk=self.agent.pk).aupdate(
            problem=" ".join(self.problems)
        )

        return self.problems

    async def _source(self, organisation) -> KnowledgeSource:
        name = f"Home page demo: {self.agent.slug}"
        source = await KnowledgeSource.objects.filter(
            organisation=organisation, name=name
        ).afirst()
        return source or await create_source(organisation_id=organisation.id, name=name)

    async def _teach(self, source: KnowledgeSource) -> None:
        """Make its knowledge match: add, replace what changed, drop the rest."""

        wanted = {fact.title: fact.content async for fact in self.agent.facts.all()}

        if self.agent.knows_kora:
            wanted |= await self._about_kora()

        existing = {
            row.title: row
            async for row in KnowledgeDocument.objects.filter(source_id=source.id)
        }
        for title, content in wanted.items():
            old = existing.get(title)
            if (
                old
                and old.status == KnowledgeDocument.Status.INDEXED
                and old.content == content.strip()
            ):
                continue

            added = await ingest_document(
                organisation_id=source.organisation_id,
                source_id=source.id,
                title=title,
                content=content,
            )
            if added.status != KnowledgeDocument.Status.INDEXED:
                self.problems.append(f'It can\'t search "{title}" yet.')
            if old:
                await _forget(source, old)

        for title, old in existing.items():
            if title not in wanted and not self._keeps(title):
                await _forget(source, old)

    def _keeps(self, title: str) -> bool:
        """Pages we couldn't read this time stay, rather than being forgotten."""

        about_kora = title.startswith(DOCS_PREFIX) or title == PLANS_TITLE
        return about_kora and self.agent.knows_kora

    async def _about_kora(self) -> dict[str, str]:
        pages = await sync_to_async(read_docs, thread_sensitive=False)(self.docs)
        if not pages:
            self.problems.append("Our documentation was not found.")

        try:
            pages[PLANS_TITLE] = await _plans_text()
        except (KoraError, OSError) as exc:
            logger.warning("Plans not added to the demo: %s", exc)
            self.problems.append("Plans could not be read from billing.")

        return pages

    async def _go_live(self, organisation, centre, source) -> None:
        wanted = agent_config(
            greeting=self.agent.greeting,
            instructions=self.agent.instructions,
            voice=self.agent.voice,
            source_id=source.id,
        )

        voice_agent = await (
            VoiceAgent.objects.select_related("active_version")
            .filter(pk=self.agent.voice_agent_id)
            .afirst()
        )
        if voice_agent is None:
            voice_agent = await create_voice_agent(
                organisation=organisation,
                contact_centre=centre,
                name=f"Home page: {self.agent.name}",
            )
            await DemoAgent.objects.filter(pk=self.agent.pk).aupdate(
                voice_agent=voice_agent
            )
        elif voice_agent.active_version and _says_the_same(
            voice_agent.active_version.config, wanted
        ):
            return

        version = await create_voice_agent_version(
            voice_agent=voice_agent, config=wanted
        )
        await publish_voice_agent_version(version=version)


def agent_config(
    *, greeting: str, instructions: str, voice: str, source_id
) -> dict[str, Any]:
    """Speak, search and hang up. Everything else is off."""

    return {
        "greeting": greeting,
        "system_prompt": instructions,
        "mode": "voice",
        "tools": ["search_approved_knowledge", "end_interaction"],
        "knowledge_source_ids": [str(source_id)],
        # Each call gets the shorter limit from the demo settings.
        "max_call_seconds": LONGEST_CALL_SECONDS,
        "recording_required": False,
        "simulation_recording": False,
        "pipeline": {
            "tts": {
                "provider": VOICE_PROVIDER,
                "model": DEFAULT_TTS_MODEL,
                "voice": voice_for(voice).provider_id,
            }
        },
        # The agent speaks first: the visitor has just pressed Start talking.
        "welcome_config": {"user_speak_first": False, "message": greeting},
        "escalation_config": {"enable_escalation": False},
    }


def _says_the_same(live: dict[str, Any], wanted: dict[str, Any]) -> bool:
    # The voice is left out because every call sets its own.
    parts = ("greeting", "system_prompt", "knowledge_source_ids", "max_call_seconds")
    return all(live.get(part) == wanted[part] for part in parts)


async def _forget(source: KnowledgeSource, document: KnowledgeDocument) -> None:
    await delete_document(
        organisation_id=source.organisation_id,
        source_id=source.id,
        document_id=document.id,
    )


def read_docs(folder: Path) -> dict[str, str]:
    """Title and plain text of each documentation page a visitor may ask about."""

    pages = {}
    for pattern in DOCS_FOR_VISITORS:
        for path in sorted(folder.glob(pattern)):
            text = path.read_text()
            title = re.search(r'^title: "(.+)"$', text, re.MULTILINE)
            body = text.split("---\n", 2)[-1]
            body = re.sub(r"^import .*$", "", body, flags=re.MULTILINE)
            body = re.sub(r"```mermaid.*?```", "", body, flags=re.DOTALL)
            body = re.sub(r"</?[A-Z][^>]*>", "", body).strip()
            if body:
                name = title.group(1) if title else path.stem
                pages[f"{DOCS_PREFIX}{name}"] = body

    return pages


async def _plans_text() -> str:
    from apps.billing.services.plans.subscriptions import public_plan_catalog

    lines = []
    for plan in await public_plan_catalog():
        plan = plan if isinstance(plan, dict) else plan.dict()
        workspace = plan["workspace_monthly_amount_cents"] / 100
        seat = plan["seat_amount_cents"] / 100
        lines.append(
            f"{plan['name']} (billed {plan['interval']}): {plan['currency']} "
            f"{workspace:,.0f} a month for the workspace, plus {plan['currency']} "
            f"{seat:,.0f} for each seat. Includes: {', '.join(plan['features'])}."
        )

    if not lines:
        raise ValidationError("No public plans.")

    return "Kora's current plans.\n\n" + "\n".join(lines)


@atomic_core
def _hidden_workspace() -> tuple[Organisation, ContactCentre]:
    organisation, _ = Organisation.objects.get_or_create(
        slug=DEMO_WORKSPACE_SLUG,
        defaults={
            "name": "Kora home page demo",
            "status": Organisation.Status.ACTIVE,
        },
    )

    centre, _ = ContactCentre.objects.get_or_create(
        organisation=organisation,
        name="Home page demo",
        defaults={"timezone": organisation.default_timezone},
    )
    return organisation, centre

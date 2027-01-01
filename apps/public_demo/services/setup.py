"""Fill an empty demo with the four starting agents, and put every agent live."""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from apps.common.base_service import BaseService
from apps.common.db import atomic_core
from apps.public_demo.models import DemoAgent, DemoFact
from apps.public_demo.services.publishing import PublishDemoAgentService
from apps.public_demo.starting_agents import STARTING_AGENTS


@dataclass
class SetUpReport:
    live: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


class SetUpPublicDemoService(BaseService):
    def __init__(self, *, docs: Path):
        self.docs = docs

    async def process(self, *args: Any, **kwargs: Any) -> SetUpReport:
        # Once there are agents, the admin decides: one deleted there stays gone.
        if not await DemoAgent.objects.aexists():
            await add_starting_agents()

        report = SetUpReport()
        async for agent in DemoAgent.objects.all():
            problems = await PublishDemoAgentService(agent, docs=self.docs).process()
            report.live.append(agent.name)
            report.warnings += [f"{agent.name}: {problem}" for problem in problems]

        return report


@atomic_core
def add_starting_agents() -> None:
    for place, start in enumerate(STARTING_AGENTS, start=1):
        agent = DemoAgent.objects.create(
            slug=start.slug,
            name=start.name,
            business=start.business,
            description=start.description,
            suggestions=list(start.suggestions),
            voice=start.voice,
            greeting=start.greeting,
            instructions=start.instructions,
            knows_kora=start.knows_kora,
            position=place * 10,
        )
        for title, content in start.records:
            DemoFact.objects.create(demo_agent=agent, title=title, content=content)

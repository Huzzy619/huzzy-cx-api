"""What the home page shows before a call: the agents, voices and samples."""

import logging
from typing import Any

from apps.assistant.services.voice.preferences import VoiceSampleService, voices_out
from apps.common.base_service import BaseService
from apps.common.exceptions import NotFoundError
from apps.public_demo.models import DemoAgent, DemoSettings
from apps.public_demo.repositories import demo_agent_repository
from apps.public_demo.services.safety import demo_problems
from apps.telephony.services.livekit.control import get_livekit_control

logger = logging.getLogger(__name__)


def can_take_calls(demo: DemoSettings) -> bool:
    return demo.is_on and get_livekit_control() is not None


async def demo_is_on() -> bool:
    return can_take_calls(await DemoSettings.aload())


def is_safe(agent: DemoAgent) -> bool:
    voice_agent = agent.voice_agent
    if voice_agent is None or voice_agent.active_version is None:
        return False

    problems = demo_problems(voice_agent.active_version.config or {})
    if problems:
        logger.error("Demo agent %s is hidden: %s", agent.slug, " ".join(problems))

    return not problems


class ListDemoAgentsService(BaseService):
    async def process(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        demo = await DemoSettings.aload()
        agents = []

        if can_take_calls(demo):
            agents = [
                row async for row in demo_agent_repository.published() if is_safe(row)
            ]

        return {
            "agents": agents,
            "max_call_seconds": demo.max_call_seconds,
        }


class ListDemoVoicesService(BaseService):
    async def process(self, *args: Any, **kwargs: Any) -> list[dict[str, str]]:
        return voices_out() if await demo_is_on() else []


class DemoVoiceSampleService(BaseService):
    def __init__(self, *, slug: str):
        self.slug = slug

    async def process(self, *args: Any, **kwargs: Any) -> bytes:
        if not await demo_is_on():
            raise NotFoundError("The demo is not available.")
        return await VoiceSampleService(slug=self.slug).process()

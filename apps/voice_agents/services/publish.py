"""BaseService wrappers for voice agent control-plane operations."""

from __future__ import annotations

from typing import Any

from asgiref.sync import sync_to_async

from apps.common.base_service import BaseService
from apps.voice_agents.services import sessions as voice_services


class PublishVoiceAgentVersionService(BaseService):
    def __init__(self, **kwargs: Any):
        self.kwargs = kwargs

    async def process(self, *args: Any, **kwargs: Any):
        return await sync_to_async(voice_services.publish_voice_agent_version)(
            **self.kwargs
        )

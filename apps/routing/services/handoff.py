"""BaseService wrappers for escalation handoff."""

from __future__ import annotations

from typing import Any

from apps.common.base_service import BaseService
from apps.routing import services as routing_services


class RequestHumanHandoffService(BaseService):
    def __init__(self, **kwargs: Any):
        self.kwargs = kwargs

    async def process(self, *args: Any, **kwargs: Any):
        return await routing_services.request_human_handoff(**self.kwargs)

"""BaseService wrappers for telephony ingress."""

from __future__ import annotations

from typing import Any

from asgiref.sync import sync_to_async

from apps.common.base_service import BaseService
from apps.telephony import services as telephony_services


class IngestProviderEventService(BaseService):
    def __init__(self, *, event):
        self.event = event

    async def process(self, *args: Any, **kwargs: Any):
        return await sync_to_async(telephony_services.ingest_provider_event)(
            event=self.event
        )

"""BaseService wrappers for telephony ingress."""

from __future__ import annotations

from typing import Any

from apps.common.base_service import BaseService
from apps.telephony.services.events import (
    ingest_provider_event,
    ingest_provider_events,
)


class IngestProviderEventService(BaseService):
    def __init__(self, *, event):
        self.event = event

    async def process(self, *args: Any, **kwargs: Any):
        return await ingest_provider_event(event=self.event)


class IngestProviderEventsService(BaseService):
    def __init__(self, *, events):
        self.events = events

    async def process(self, *args: Any, **kwargs: Any):
        return await ingest_provider_events(events=self.events)


class IngestLiveKitWebhookService(BaseService):
    def __init__(self, *, events):
        self.events = events

    async def process(self, *args: Any, **kwargs: Any):
        from apps.telephony.services.ingress import ingest_livekit_events

        return await ingest_livekit_events(events=self.events)

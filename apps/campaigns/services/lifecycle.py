"""BaseService wrappers for campaign lifecycle operations."""

from __future__ import annotations

from typing import Any

from asgiref.sync import sync_to_async

from apps.campaigns.services import dialler as campaign_services
from apps.common.base_service import BaseService


class CreateCampaignService(BaseService):
    def __init__(self, **kwargs: Any):
        self.kwargs = kwargs

    async def process(self, *args: Any, **kwargs: Any):
        return await sync_to_async(campaign_services.create_campaign)(**self.kwargs)


class StartCampaignService(BaseService):
    def __init__(self, *, campaign, actor=None):
        self.campaign = campaign
        self.actor = actor

    async def process(self, *args: Any, **kwargs: Any):
        return await sync_to_async(campaign_services.start_campaign)(
            campaign=self.campaign, actor=self.actor
        )

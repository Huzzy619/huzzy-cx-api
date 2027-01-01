"""What telephony the organisation can use (SIP, PSTN, WhatsApp voice)."""

from typing import Any

from apps.common.base_service import BaseService
from apps.organisations.repositories import organisation_repository
from apps.telephony.services.setup.capabilities import (
    telephony_capabilities,
    whatsapp_voice_settings_for,
)


class TelephonyConfigService(BaseService):
    def __init__(self, *, organisation_id):
        self.organisation_id = organisation_id

    async def process(self, *args: Any, **kwargs: Any) -> dict:
        org = await organisation_repository.afilter_first(pk=self.organisation_id)
        caps = telephony_capabilities(organisation=org)
        return {
            "sip_uri": caps["sip_uri"],
            "sip_pstn": caps["sip_pstn"],
            "whatsapp_voice": caps["whatsapp_voice"],
            "whatsapp_voice_platform": caps["whatsapp_voice_platform"],
            "whatsapp_connector_available": caps["whatsapp_voice"],
            "cloud_worker_required": caps["cloud_worker_required"],
        }


class WhatsAppStatusService(BaseService):
    def __init__(self, *, organisation_id):
        self.organisation_id = organisation_id

    async def process(self, *args: Any, **kwargs: Any) -> dict:
        org = await organisation_repository.afilter_first(pk=self.organisation_id)
        if org is None:
            return {"available": False}

        return {"available": whatsapp_voice_settings_for(org)["enabled"]}

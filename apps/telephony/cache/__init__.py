"""Telephony setup reads: SIP trunks (with their numbers) and WhatsApp voice."""

from apps.common.cache_layer import BaseCacheRepository, Scope
from apps.telephony.schemas import SipTrunkRead, WhatsAppConnectionRead


class TrunksCache(BaseCacheRepository[list[SipTrunkRead]]):
    domain = "trunks"
    scope = Scope.ORG
    schema = list[SipTrunkRead]
    ttl = 600


class WhatsAppConnectionsCache(BaseCacheRepository[list[WhatsAppConnectionRead]]):
    domain = "whatsapp-connections"
    scope = Scope.ORG
    schema = list[WhatsAppConnectionRead]
    ttl = 600


trunks_cache = TrunksCache()
whatsapp_connections_cache = WhatsAppConnectionsCache()

"""The organisation's messaging channels (home page and settings)."""

from apps.common.cache_layer import BaseCacheRepository, Scope
from apps.messaging.schemas import MessagingChannelRead


class MessagingChannelsCache(BaseCacheRepository[list[MessagingChannelRead]]):
    domain = "messaging-channels"
    scope = Scope.ORG
    schema = list[MessagingChannelRead]
    ttl = 600


messaging_channels_cache = MessagingChannelsCache()

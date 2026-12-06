from apps.common.cache_layer import invalidates_on
from apps.messaging.cache import messaging_channels_cache
from apps.messaging.models import MessagingChannel


@invalidates_on(MessagingChannel)
def messaging_channel_changed(channel, *, deleted):
    messaging_channels_cache.invalidate(scope_id=channel.organisation_id)

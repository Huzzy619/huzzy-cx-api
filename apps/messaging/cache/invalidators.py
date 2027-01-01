"""Clears cached channel data when a messaging channel or voice agent changes."""

from apps.common.cache_layer import invalidates_on
from apps.messaging.cache import messaging_channels_cache
from apps.messaging.models import MessagingChannel
from apps.voice_agents.models import VoiceAgent


# The list names the agent that answers each channel.
@invalidates_on(MessagingChannel, VoiceAgent)
def messaging_channel_changed(row, *, deleted):
    messaging_channels_cache.invalidate(scope_id=row.organisation_id)

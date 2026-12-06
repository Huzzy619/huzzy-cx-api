"""Routing setup reads: centres, their queues and channel connections.

They change rarely and are read on most settings pages, so they share one
generation per organisation: any centre, queue or connection write refreshes
all of them.
"""

from apps.common.cache_layer import BaseCacheRepository, Scope
from apps.contact_centres.schemas import (
    ChannelConnectionRead,
    ContactCentreRead,
    QueueRead,
)


class _RoutingCache[T](BaseCacheRepository[T]):
    scope = Scope.ORG
    ttl = 600
    generation = "routing"


class ContactCentresCache(_RoutingCache[list[ContactCentreRead]]):
    domain = "contact-centres"
    schema = list[ContactCentreRead]


class ContactCentreCache(_RoutingCache[ContactCentreRead]):
    domain = "contact-centre"  # ident: the centre id
    schema = ContactCentreRead


class QueuesCache(_RoutingCache[list[QueueRead]]):
    domain = "queues"  # ident: the centre id
    schema = list[QueueRead]


class CentreChannelsCache(_RoutingCache[list[ChannelConnectionRead]]):
    domain = "centre-channels"  # ident: the centre id
    schema = list[ChannelConnectionRead]


contact_centres_cache = ContactCentresCache()
contact_centre_cache = ContactCentreCache()
queues_cache = QueuesCache()
centre_channels_cache = CentreChannelsCache()


def routing_changed(organisation_id) -> None:
    """Refresh every routing read of an organisation (shared generation)."""

    contact_centres_cache.invalidate(scope_id=organisation_id)

"""The supervisor floor snapshot, shared by every supervisor tab.

Each open floor polls every 15 seconds (5 when its socket is down) and the
snapshot aggregates queues, people and live conversations. A three-second
entry lets a room full of supervisors share one computation; any floor change
drops it at once (``floor_live.floor_changed``).
"""

from apps.common.cache_layer import BaseCacheRepository, Scope


class FloorCache(BaseCacheRepository[dict]):
    domain = "floor"
    scope = Scope.ORG
    ttl = 3
    jitter = 0.0


floor_cache = FloorCache()

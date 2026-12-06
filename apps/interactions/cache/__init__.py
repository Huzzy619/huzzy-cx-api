"""Analytics figures (fleet home, reports, studio, phone home and reports).

Every metric in ``analytics/metrics.py`` reads all conversations in its range
into Python, so a result is kept per organisation, metric, range and filters:

- A range that reaches into the last minute is "live": kept 60 seconds.
- A range wholly in the past is kept for hours; late changes to its
  conversations still reach it through the generation below.
- Any conversation, offer or quality write bumps the organisation's
  ``analytics`` generation, retiring every cached figure at once.

Ranges are keyed to the minute, so dashboards that ask for "the last 30 days
up to now" share one entry for up to a minute instead of missing every time.
"""

from datetime import datetime, timedelta
from functools import wraps

from django.utils import timezone

from apps.common.cache_layer import BaseCacheRepository, Scope

LIVE_TTL = 60
PAST_TTL = 6 * 3600


class AnalyticsCache(BaseCacheRepository[object]):
    domain = "analytics"
    scope = Scope.ORG
    ttl = LIVE_TTL
    generation = "analytics"


analytics_cache = AnalyticsCache()


def analytics_changed(organisation_id) -> None:
    analytics_cache.invalidate(scope_id=organisation_id)


def cached_metric(function):
    """Cache ``function(organisation_id, frm, to, **options)``'s result."""

    name = function.__name__

    @wraps(function)
    async def cached(organisation_id, frm: datetime, to: datetime, **options):
        ident = {
            "metric": name,
            "from": _minute(frm),
            "to": _minute(to),
            **{key: str(value) for key, value in options.items()},
        }
        live = to >= timezone.now() - timedelta(minutes=1)
        return await analytics_cache.aget_or_build(
            lambda: function(organisation_id, frm, to, **options),
            ident,
            scope_id=organisation_id,
            ttl=LIVE_TTL if live else PAST_TTL,
        )

    cached.uncached = function  # type: ignore[attr-defined]
    return cached


def _minute(moment: datetime) -> str:
    return moment.replace(second=0, microsecond=0).isoformat()

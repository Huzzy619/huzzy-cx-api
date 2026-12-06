"""Cache counters and the circuit breaker that keeps Redis trouble invisible.

Counters are tagged with the repository's domain, so a dashboard can show the
hit ratio of each cache. Under test (logfire off) they cost nothing.
"""

import logging
import threading
import time

import logfire

logger = logging.getLogger("apps.common.cache_layer")

_lookups = logfire.metric_counter(
    "cache.lookup",
    description="Cache reads by domain and outcome (hit, miss, negative)",
)
_refreshes = logfire.metric_counter(
    "cache.refresh", description="Values rebuilt before they expired (early refresh)"
)
_errors = logfire.metric_counter(
    "cache.error", description="Redis errors the cache layer absorbed"
)
_build_time = logfire.metric_histogram(
    "cache.build_seconds", unit="s", description="Time spent rebuilding a cached value"
)
_lease_waits = logfire.metric_counter(
    "cache.lease_wait", description="Readers that waited for another reader's build"
)


def lookup(domain: str, outcome: str) -> None:
    _lookups.add(1, {"domain": domain, "outcome": outcome})


def refreshed(domain: str) -> None:
    _refreshes.add(1, {"domain": domain})


def built(domain: str, seconds: float) -> None:
    _build_time.record(seconds, {"domain": domain})


def lease_waited(domain: str, outcome: str) -> None:
    _lease_waits.add(1, {"domain": domain, "outcome": outcome})


class CircuitBreaker:
    """Skip Redis for a while after it fails several times in a row.

    While open, reads are misses and writes are dropped, so requests go
    straight to the database instead of each waiting on a socket timeout.
    """

    def __init__(self, *, failures: int = 5, cooldown: float = 5.0) -> None:
        self.failures = failures
        self.cooldown = cooldown
        self._consecutive = 0
        self._open_until = 0.0
        self._last_logged = 0.0
        self._lock = threading.Lock()

    def allows(self) -> bool:
        return time.monotonic() >= self._open_until

    def succeeded(self) -> None:
        self._consecutive = 0

    def failed(self, domain: str, error: BaseException) -> None:
        _errors.add(1, {"domain": domain, "error": type(error).__name__})
        with self._lock:
            self._consecutive += 1
            now = time.monotonic()
            if self._consecutive >= self.failures:
                self._open_until = now + self.cooldown
                self._consecutive = 0
            # One log line per cooldown is enough to notice; more is noise.
            if now - self._last_logged >= self.cooldown:
                self._last_logged = now
                logger.warning(
                    "cache_unavailable domain=%s error=%s",
                    domain,
                    error,
                    exc_info=False,
                )

    def reset(self) -> None:
        self._consecutive = 0
        self._open_until = 0.0


breaker = CircuitBreaker()

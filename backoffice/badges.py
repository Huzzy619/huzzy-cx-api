"""Sidebar badge callbacks (``badge`` keys in UNFOLD["SIDEBAR"])."""

from __future__ import annotations

from django.core.cache import cache
from django.http import HttpRequest

BADGE_TTL_SECONDS = 60


def _cached_count(key: str, compute) -> str | None:
    full_key = f"backoffice:badge:{key}"
    try:
        value = cache.get(full_key)
    except Exception:  # noqa: BLE001
        value = None
    if value is None:
        value = compute()
        try:
            cache.set(full_key, value, BADGE_TTL_SECONDS)
        except Exception:  # noqa: BLE001
            pass
    return str(value) if value else None


def outbox_problems(request: HttpRequest) -> str | None:
    from apps.common.outbox import OutboxEvent

    return _cached_count(
        "outbox_problems",
        lambda: OutboxEvent.objects.filter(
            status__in=[OutboxEvent.Status.FAILED, OutboxEvent.Status.DEAD]
        ).count(),
    )


def unresolved_provider_logs(request: HttpRequest) -> str | None:
    from apps.common.models import ProviderLog

    return _cached_count(
        "unresolved_provider_logs",
        lambda: ProviderLog.objects.filter(resolved=False).count(),
    )


def trunk_problems(request: HttpRequest) -> str | None:
    from apps.telephony.models import SipTrunk

    return _cached_count(
        "trunk_problems",
        lambda: SipTrunk.objects.filter(status=SipTrunk.Status.ERROR).count(),
    )


def integration_errors(request: HttpRequest) -> str | None:
    from apps.integrations.models import IntegrationSource

    return _cached_count(
        "integration_errors",
        lambda: IntegrationSource.objects.filter(
            status=IntegrationSource.Status.ERROR
        ).count(),
    )

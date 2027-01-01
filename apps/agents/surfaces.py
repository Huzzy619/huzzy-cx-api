"""Ring surfaces: where an Available agent can be offered work (MOB-BE-40).

A surface is one signed-in device session that renewed presence recently: a
browser tab with the desk open, or a phone. A phone with a working push token
stays ringable for ``MOBILE_PRESENCE_TTL_SECONDS`` after its last foreground
heartbeat, because a backgrounded app cannot heartbeat but still gets offers by
push. Browsers count for the normal presence lease only.

Stored next to the presence lease in the cache (one small dict per agent).
"""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass

from django.conf import settings

from apps.common.cache import cache


@dataclass(frozen=True)
class Surface:
    id: str
    kind: str  # web | mobile
    platform: str
    name: str
    seen: float
    push: bool

    def ttl(self) -> int:
        if self.kind == "mobile" and self.push:
            return int(settings.MOBILE_PRESENCE_TTL_SECONDS)
        return int(settings.AGENT_PRESENCE_TTL_SECONDS)

    def remaining(self, now: float) -> float:
        return self.seen + self.ttl() - now


def _key(organisation_id, agent_id) -> str:
    return f"presence:surfaces:{organisation_id}:{agent_id}"


def _cache_ttl() -> int:
    return max(
        int(settings.MOBILE_PRESENCE_TTL_SECONDS),
        int(settings.AGENT_PRESENCE_TTL_SECONDS),
    )


async def _load(organisation_id, agent_id) -> dict[str, Surface]:
    raw = await cache.aget(_key(organisation_id, agent_id)) or {}
    out: dict[str, Surface] = {}
    for sid, value in raw.items():
        try:
            out[sid] = Surface(**value)
        except TypeError:
            continue

    return out


async def _describe(device_session_id: str) -> tuple[str, str, str, bool] | None:
    from apps.identity.models import DeviceSession
    from apps.notifications.models import PushDevice
    from apps.notifications.services.delivery.push import app_environment

    session = await DeviceSession.objects.filter(
        pk=device_session_id, revoked_at__isnull=True
    ).afirst()
    if session is None:
        return None

    push = False

    if session.kind == DeviceSession.Kind.MOBILE:
        push = await PushDevice.objects.filter(
            device_session_id=session.pk,
            enabled=True,
            token_kind=PushDevice.TokenKind.FCM,
            app_environment=app_environment(),
        ).aexists()

    name = session.name or ("Phone" if session.kind == "mobile" else "Browser")
    return session.kind, session.platform, name, push


async def record_surface(*, organisation_id, agent_id, device_session_id) -> None:
    """This device renewed presence now."""

    if not device_session_id:
        return

    described = await _describe(str(device_session_id))
    if described is None:
        return

    kind, platform, name, push = described
    surfaces = await _load(organisation_id, agent_id)
    surfaces[str(device_session_id)] = Surface(
        id=str(device_session_id),
        kind=kind,
        platform=platform,
        name=name,
        seen=time.time(),
        push=push,
    )

    now = time.time()
    live = {sid: s for sid, s in surfaces.items() if s.remaining(now) > 0}
    await cache.aset(
        _key(organisation_id, agent_id),
        {sid: asdict(s) for sid, s in live.items()},
        timeout=_cache_ttl(),
    )


async def live_surfaces(*, organisation_id, agent_id) -> list[Surface]:
    now = time.time()
    surfaces = await _load(organisation_id, agent_id)
    live = [s for s in surfaces.values() if s.remaining(now) > 0]

    return sorted(live, key=lambda s: (s.kind != "mobile", s.name))


async def phone_lease_seconds(*, organisation_id, agent_id) -> int:
    """Seconds a push-capable phone still keeps this agent routable (0 = none)."""

    now = time.time()
    remaining = [
        s.remaining(now)
        for s in (await _load(organisation_id, agent_id)).values()
        if s.kind == "mobile" and s.push
    ]
    return max(0, int(max(remaining, default=0)))


async def ringable_phone_sessions(*, organisation_id, agent_id) -> list[str]:
    """Device sessions to push an offer to."""

    return [
        s.id
        for s in await live_surfaces(organisation_id=organisation_id, agent_id=agent_id)
        if s.kind == "mobile" and s.push
    ]


async def clear_surfaces(*, organisation_id, agent_id) -> None:
    await cache.adelete(_key(organisation_id, agent_id))

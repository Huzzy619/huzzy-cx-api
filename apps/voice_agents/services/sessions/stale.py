"""Fail sessions whose agent never arrived.

A session stays ``initializing`` when no worker picked the job up. Once its
room is gone, nothing will ever finish it.
"""

import logging
from datetime import timedelta

from django.utils import timezone

from apps.telephony.services.livekit.media_plane import media_plane
from apps.voice_agents.models import VoiceSession

logger = logging.getLogger(__name__)

STALE_AFTER = timedelta(minutes=10)
_BATCH = 200


async def fail_stale_sessions() -> int:
    """Fail sessions that never got past starting and have no room any more.

    If the rooms cannot be listed, nothing is failed: a live call must not be
    closed by mistake. The status is checked again in the update.
    """

    cutoff = timezone.now() - STALE_AFTER
    stale = [
        row
        async for row in VoiceSession.objects.filter(
            status=VoiceSession.Status.INITIALIZING, created_at__lt=cutoff
        ).order_by("created_at")[:_BATCH]
    ]

    failed = 0
    for plane_name in {row.media_plane for row in stale}:
        rows = [row for row in stale if row.media_plane == plane_name]
        control = media_plane(plane_name).control()
        if control is None:
            continue

        try:
            live = await control.existing_rooms(
                [row.room_name for row in rows if row.room_name]
            )
        except Exception:  # noqa: BLE001 - never guess while LiveKit is down
            logger.exception("Could not list rooms on the %s plane", plane_name)
            continue

        for row in rows:
            if row.room_name in live:
                continue
            failed += await VoiceSession.objects.filter(
                pk=row.pk, status=VoiceSession.Status.INITIALIZING
            ).aupdate(
                status=VoiceSession.Status.FAILED,
                ended_at=timezone.now(),
                termination_reason="never_started",
                updated_at=timezone.now(),
            )

    return failed

"""Retention and scheduled housekeeping tasks."""

from apps.common.tasks import shared_task


@shared_task
def enforce_recording_retention(limit: int = 500) -> dict[str, int]:
    from apps.interactions.retention import (
        purge_expired_recordings,
        purge_expired_transcripts,
    )

    return {
        "recordings_purged": purge_expired_recordings(limit=limit),
        "transcripts_purged": purge_expired_transcripts(limit=limit),
    }

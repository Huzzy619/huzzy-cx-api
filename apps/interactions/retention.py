"""Recording/transcript retention enforcement.

Artifacts are purged once their retention date passes. Deletion of the actual
object is delegated to the injected ``delete_object`` callable (the platform
holds no storage credentials in the database); the DB row is marked ``purged``
and its key is cleared so a leaked row can never reference real data.
"""

from collections.abc import Callable

from django.utils import timezone

from apps.interactions.models import CallRecording, CallTranscript

_delete_object: Callable[[str], None] | None = None
# Called with (organisation_id, interaction_id) after a transcript is purged,
# so copies kept elsewhere (Ask Kora's search chunks) go with it.
_transcript_purged: list[Callable[..., None]] = []


def set_object_deleter(deleter: Callable[[str], None] | None) -> None:
    global _delete_object
    _delete_object = deleter


def on_transcript_purged(callback: Callable[..., None]) -> None:
    if callback not in _transcript_purged:
        _transcript_purged.append(callback)


def _destroy(storage_key: str) -> None:
    if storage_key and _delete_object is not None:
        _delete_object(storage_key)


def purge_expired_recordings(*, limit: int = 500) -> int:
    now = timezone.now()
    purged = 0
    for recording in (
        CallRecording.objects.select_for_update()
        .filter(
            status=CallRecording.Status.AVAILABLE,
            retention_due_at__isnull=False,
            retention_due_at__lte=now,
        )
        .order_by("retention_due_at")[:limit]
    ):
        _destroy(recording.object_key)
        recording.status = CallRecording.Status.PURGED
        recording.purged_at = now
        recording.object_key = ""
        recording.save(
            update_fields=["status", "purged_at", "object_key", "updated_at"]
        )
        purged += 1

    return purged


def purge_expired_transcripts(*, limit: int = 500) -> int:
    now = timezone.now()
    purged = 0
    for transcript in (
        CallTranscript.objects.select_for_update()
        .filter(
            status=CallTranscript.Status.AVAILABLE,
            retention_due_at__isnull=False,
            retention_due_at__lte=now,
        )
        .order_by("retention_due_at")[:limit]
    ):
        _destroy(transcript.storage_key)
        transcript.status = CallTranscript.Status.PURGED
        transcript.purged_at = now
        transcript.storage_key = ""
        transcript.save(
            update_fields=["status", "purged_at", "storage_key", "updated_at"]
        )

        for callback in _transcript_purged:
            callback(
                organisation_id=transcript.organisation_id,
                interaction_id=transcript.interaction_id,
            )

        purged += 1

    return purged

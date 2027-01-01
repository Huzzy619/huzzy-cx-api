"""Free lines nobody is using, and delete what visitors said after 30 days."""

import logging
from datetime import timedelta
from typing import Any

from asgiref.sync import sync_to_async
from django.utils import timezone

from apps.common.base_service import BaseService
from apps.common.db import atomic_core
from apps.public_demo.models import DemoCall, DemoSettings
from apps.public_demo.repositories import demo_call_repository
from apps.public_demo.services.calls import hang_up
from apps.telephony.services.livekit.control import get_livekit_control

logger = logging.getLogger(__name__)

# The agent hangs up at the limit; the server steps in a little later.
OVERRUN = timedelta(seconds=15)
# How long a visitor has to allow the microphone and join.
TIME_TO_JOIN = timedelta(seconds=45)
# The home page and the privacy page promise this.
TEXT_KEPT = timedelta(days=30)
VISITOR_PREFIX = "visitor-"


class CloseFinishedDemoCallsService(BaseService):
    """The server's own time limit. It holds even if the agent never hangs up."""

    async def process(self, *args: Any, **kwargs: Any) -> int:
        closed = 0
        demo = await DemoSettings.aload()
        limit = timedelta(seconds=demo.max_call_seconds)
        async for call in demo_call_repository.open():
            age = timezone.now() - call.started_at
            if age > limit + OVERRUN:
                reason = DemoCall.EndReason.TIME_LIMIT
            elif age > TIME_TO_JOIN and await _visitor_has_left(call):
                reason = DemoCall.EndReason.FINISHED
            else:
                continue

            closed += await hang_up(call, reason=reason)

        return closed


async def _visitor_has_left(call: DemoCall) -> bool:
    control = get_livekit_control()
    if control is None:
        return False

    try:
        people = await control.list_participants(call.call_name)
    except Exception as exc:  # noqa: BLE001 - never guess while it is down
        if getattr(exc, "code", "") == "not_found":
            return True

        logger.exception("Could not look at demo call %s", call.id)
        return False

    return not any(row["identity"].startswith(VISITOR_PREFIX) for row in people)


class DeleteOldDemoTextsService(BaseService):
    def __init__(self, *, limit: int = 200):
        self.limit = limit

    async def process(self, *args: Any, **kwargs: Any) -> int:
        cutoff = timezone.now() - TEXT_KEPT
        calls = [
            row
            async for row in demo_call_repository.with_text_before(cutoff)[: self.limit]
        ]
        deleted = 0
        for call in calls:
            try:
                await _delete_text(call)
                deleted += 1
            except Exception:  # noqa: BLE001 - kept, and tried again next hour
                logger.exception("Could not delete the text of demo call %s", call.id)

        return deleted


async def _delete_text(call: DemoCall) -> None:
    from apps.interactions.models import Interaction

    interactions = [
        row
        async for row in Interaction.objects.filter(
            is_simulation=True, provider_call_id=call.call_name
        )
    ]
    # The stored file first: once the rows are cleared nothing points to it.
    for interaction in interactions:
        await sync_to_async(_delete_transcript_file, thread_sensitive=False)(
            interaction.id
        )

    await _clear_rows(call_id=call.id, interactions=interactions)


def _delete_transcript_file(interaction_id) -> None:
    from apps.interactions.services.transcripts import artifacts

    client = artifacts._s3_client()
    if client is None:
        return  # without storage no file was ever written

    client.delete_object(
        Bucket=artifacts._bucket(), Key=artifacts.transcript_storage_key(interaction_id)
    )


@atomic_core
def _clear_rows(*, call_id, interactions: list) -> None:
    """Empty every column that can hold words from the call."""

    from apps.assistant.models import InteractionChunk
    from apps.interactions.models import (
        CallTranscript,
        InteractionEvent,
        InteractionSummary,
        PostCallPipelineJob,
        QualityEvaluation,
    )
    from apps.voice_agents.models import VoiceSession, VoiceToolInvocation

    now = timezone.now()
    ids = [row.id for row in interactions]
    CallTranscript.objects.filter(interaction_id__in=ids).update(
        status=CallTranscript.Status.PURGED,
        storage_key="",
        purged_at=now,
        updated_at=now,
    )

    InteractionEvent.objects.filter(interaction_id__in=ids).update(payload={})
    VoiceSession.objects.filter(interaction_id__in=ids).update(decision_trace=[])
    VoiceToolInvocation.objects.filter(voice_session__interaction_id__in=ids).update(
        result={}
    )

    for model in (
        InteractionSummary,
        QualityEvaluation,
        PostCallPipelineJob,
        InteractionChunk,
    ):
        model.objects.filter(interaction_id__in=ids).delete()

    DemoCall.objects.filter(pk=call_id).update(
        text_deleted_at=now, visitor_hash="", updated_at=now
    )

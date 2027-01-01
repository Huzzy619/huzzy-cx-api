"""What people said on a call, as opposed to what the AI agent's session heard.

The voice worker listens to direct calls and to handed-off calls, and reports the
turns once, when the call is over. They are kept as interaction events, so the
stored transcript can always be rebuilt from the AI's part plus the people's part,
whichever arrives first.
"""

from datetime import timedelta

from django.utils import timezone

from apps.interactions.models import Interaction, InteractionEvent

REQUESTED = "human_transcript.requested"
REPORTED = "voice_session.human_report"
AI_REPORT = "voice_session.report"

# Past this, post-call work goes on with whatever there is.
GRACE = timedelta(minutes=2)


async def note_requested(*, interaction: Interaction, request_id: str) -> None:
    """The worker was asked to transcribe, so post-call work should wait for it."""

    await InteractionEvent.objects.aget_or_create(
        source=InteractionEvent.Source.SYSTEM,
        source_scope=str(interaction.id),
        source_event_id=f"{REQUESTED}:{request_id}",
        defaults={
            "organisation_id": interaction.organisation_id,
            "interaction": interaction,
            "event_type": REQUESTED,
            "occurred_at": timezone.now(),
        },
    )


async def human_history(interaction: Interaction) -> list[dict]:
    turns: list[dict] = []
    async for event in InteractionEvent.objects.filter(
        interaction=interaction, event_type=REPORTED
    ).order_by("received_at"):
        turns.extend((event.payload or {}).get("history") or [])

    return turns


async def store_human_report(interaction: Interaction) -> None:
    """Rebuild the transcript now that the people's part is known."""

    from apps.interactions.services.transcripts.artifacts import (
        persist_transcript_from_report,
    )

    ai_event = await (
        InteractionEvent.objects.filter(interaction=interaction, event_type=AI_REPORT)
        .order_by("-received_at")
        .afirst()
    )
    if ai_event is None and not await human_history(interaction):
        return  # Nobody spoke: there is no transcript to store.

    await persist_transcript_from_report(
        interaction=interaction, report=ai_event.payload if ai_event else {}
    )


async def awaiting_human_transcript(interaction: Interaction) -> bool:
    if (
        interaction.ended_at is not None
        and timezone.now() - interaction.ended_at > GRACE
    ):
        return False

    events = InteractionEvent.objects.filter(interaction=interaction)
    return (
        await events.filter(event_type=REQUESTED).aexists()
        and not await events.filter(event_type=REPORTED).aexists()
    )

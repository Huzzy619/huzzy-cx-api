"""Post-call enrichment used by Temporal activities.

The workflow calls these through HTTP. A completed core job is returned as
stored, so a retry does not call the model again.
"""

import hashlib
import logging
import re
from typing import Any

from django.conf import settings

from apps.ai_core import LlmUnavailable, PostCallSummarizer, deterministic_summary
from apps.ai_core.transcript import conversation_text
from apps.ai_core.usage import ai_job, total_tokens
from apps.common.db import atomic_core
from apps.common.exceptions import NotFoundError
from apps.common.middleware import current_correlation_id
from apps.common.redaction import redact
from apps.integrations.services.telemetry import capture_event, record_langsmith_run
from apps.interactions.models import (
    Interaction,
    InteractionAssignment,
    InteractionEvent,
    InteractionSummary,
    PostCallPipelineJob,
)
from apps.interactions.origin import is_direct_call

logger = logging.getLogger(__name__)

# More than any real conversation; the model gets a shortened text (transcript.py).
MAX_EVENTS = 400

_EMAIL = re.compile(r"[A-Z0-9._%+\-]+@[A-Z0-9.\-]+\.[A-Z]{2,}", re.IGNORECASE)
_LONG_DIGITS = re.compile(r"\d{8,}")


def _mask_contact_details(text: str) -> str:
    cleaned = _EMAIL.sub("[redacted-email]", text)
    return _LONG_DIGITS.sub("[redacted-number]", cleaned)


def redact_value(value: Any) -> Any:
    """Secret keys dropped, and emails and long numbers masked."""

    return redact(value, clean_text=_mask_contact_details)


async def _interaction(*, interaction_id, organisation_id) -> Interaction:
    row = await (
        Interaction.objects.filter(pk=interaction_id, organisation_id=organisation_id)
        .select_related("organisation")
        .afirst()
    )
    if row is None:
        raise NotFoundError("Interaction not found.")

    return row


async def _timeline(interaction: Interaction) -> list[dict]:
    events = InteractionEvent.objects.filter(interaction=interaction).order_by(
        "occurred_at", "received_at"
    )[:MAX_EVENTS]
    return [
        {
            "event_type": event.event_type,
            "occurred_at": (
                event.occurred_at.isoformat() if event.occurred_at else None
            ),
            "payload": redact_value(event.payload),
        }
        async for event in events
    ]


def _mode() -> str:
    return str(getattr(settings, "TEMPORAL_POSTCALL", "off") or "off")


async def _job(interaction, stage: str) -> PostCallPipelineJob | None:
    return await PostCallPipelineJob.objects.filter(
        interaction=interaction,
        source=PostCallPipelineJob.Source.TEMPORAL,
        stage=stage,
        status=PostCallPipelineJob.Status.COMPLETED,
    ).afirst()


@atomic_core
def _save_job(
    interaction,
    stage: str,
    result: dict,
    *,
    input_tokens: int = 0,
    output_tokens: int = 0,
) -> dict:
    PostCallPipelineJob.objects.update_or_create(
        interaction=interaction,
        source=PostCallPipelineJob.Source.TEMPORAL,
        stage=stage,
        defaults={
            "organisation": interaction.organisation,
            "status": PostCallPipelineJob.Status.COMPLETED,
            "result": result,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
        },
    )
    return result


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


async def _has_human(interaction: Interaction) -> bool:
    """An AI agent handed the call to a person. A direct call had no AI."""

    if is_direct_call(interaction):
        return False
    return await InteractionAssignment.objects.filter(
        interaction=interaction, status=InteractionAssignment.Status.ACCEPTED
    ).aexists()


def _draft(interaction: Interaction, summary_text: str, *, has_human: bool) -> dict:
    disposition = interaction.disposition_code or ""
    return {
        "executive_summary": summary_text,
        "primary_intent": "human_handoff" if has_human else "resolve",
        "issue_category": disposition or "general",
        "disposition_draft": disposition,
    }


async def ensure_transcript_redacted(*, interaction_id, organisation_id) -> dict:
    interaction = await _interaction(
        interaction_id=interaction_id, organisation_id=organisation_id
    )
    stored = await _job(interaction, PostCallPipelineJob.Stage.REDACTED)
    if stored is not None:
        return stored.result

    from apps.interactions.models import CallTranscript
    from apps.interactions.services.transcripts.artifacts import get_transcript_text
    from apps.messaging.services.text_agent.transcript import ensure_chat_transcript

    await ensure_chat_transcript(interaction)

    transcript_row = await (
        CallTranscript.objects.filter(interaction=interaction)
        .exclude(status=CallTranscript.Status.PURGED)
        .order_by("-created_at")
        .afirst()
    )

    transcript_text = ""

    if transcript_row is not None:
        transcript_text = await get_transcript_text(transcript=transcript_row) or ""

    timeline = await _timeline(interaction)

    if transcript_text:
        # Prefer LiveKit session-report transcript as the summarizer input.
        timeline = [
            {
                "event_type": "transcript.line",
                "occurred_at": None,
                "payload": {"text": line},
            }
            for line in transcript_text.splitlines()
            if line.strip()
        ] or timeline

    logger.info(
        "postcall redact interaction=%s correlation=%s events=%s transcript_chars=%s",
        interaction.id,
        current_correlation_id(),
        len(timeline),
        len(transcript_text),
    )

    return await _save_job(
        interaction,
        PostCallPipelineJob.Stage.REDACTED,
        {
            "event_count": len(timeline),
            "timeline": timeline,
            "transcript_chars": len(transcript_text),
        },
    )


@atomic_core
def _store_core_summary(
    interaction: Interaction, produced, draft: dict, digest: str
) -> dict:
    summary, _created = InteractionSummary.objects.get_or_create(
        interaction=interaction,
        version=1,
        defaults={
            "organisation": interaction.organisation,
            "review_status": InteractionSummary.ReviewStatus.DRAFT,
        },
    )

    if _mode() == "temporal":
        summary.summary = produced.summary
        summary.executive_summary = produced.summary
        summary.primary_intent = draft["primary_intent"]
        summary.issue_category = draft["issue_category"]
        summary.disposition_draft = draft["disposition_draft"]
        summary.structured_outcome = produced.structured_outcome
        summary.model_name = produced.model_name
        summary.prompt_version = produced.prompt_version
        summary.memory_topic = produced.memory_topic
        summary.memory_note = produced.memory_note
        summary.status = InteractionSummary.Status.COMPLETED
        summary.review_status = InteractionSummary.ReviewStatus.DRAFT

    summary.temporal_executive_summary = produced.summary
    summary.temporal_disposition = draft["disposition_draft"]
    summary.temporal_summary_hash = digest
    summary.temporal_token_total = 0
    summary.save()
    result = {**draft, "model_name": produced.model_name, "token_total": 0}

    return _save_job.sync(interaction, PostCallPipelineJob.Stage.CORE, result)


def _predates_disposition(result: dict, interaction: Interaction) -> bool:
    """True for a draft made during after-call work, before the agent chose."""

    chosen = interaction.disposition_code or ""
    return bool(chosen) and result.get("disposition_draft") != chosen


async def extract_core_wrapup(*, interaction_id, organisation_id) -> dict:
    interaction = await _interaction(
        interaction_id=interaction_id, organisation_id=organisation_id
    )
    stored = await _job(interaction, PostCallPipelineJob.Stage.CORE)
    if stored is not None and not _predates_disposition(stored.result, interaction):
        return stored.result

    redacted = await _job(interaction, PostCallPipelineJob.Stage.REDACTED)
    timeline = (
        redacted.result.get("timeline") if redacted else None
    ) or await _timeline(interaction)
    has_human = await _has_human(interaction)
    summarizer = PostCallSummarizer()

    try:
        produced = await summarizer.summarize(
            organisation_id=interaction.organisation_id,
            timeline=timeline,
            direction=interaction.direction,
            disposition_code=interaction.disposition_code,
            has_human_handoff=has_human,
            channel=interaction.channel,
        )
    except LlmUnavailable:
        produced = deterministic_summary(
            direction=interaction.direction,
            disposition_code=interaction.disposition_code,
            duration_seconds=None,
            has_human_handoff=has_human,
        )

    draft = _draft(interaction, produced.summary, has_human=has_human)
    result = await _store_core_summary(
        interaction, produced, draft, _hash(produced.summary)
    )
    await _observe(
        interaction, stage="core", model_name=produced.model_name, token_total=0
    )

    logger.info(
        "postcall core interaction=%s correlation=%s model=%s",
        interaction.id,
        current_correlation_id(),
        produced.model_name,
    )

    return result


async def push_summary_ready(*, interaction_id, organisation_id) -> dict:
    from apps.routing.screen_pop import publish_workspace_frame

    interaction = await _interaction(
        interaction_id=interaction_id, organisation_id=organisation_id
    )
    summary = await InteractionSummary.objects.filter(
        interaction=interaction, version=1
    ).afirst()
    text = ""
    intent = ""
    category = ""
    disposition = ""

    if summary is not None:
        text = summary.temporal_executive_summary or summary.executive_summary
        intent = summary.primary_intent
        category = summary.issue_category
        disposition = summary.temporal_disposition or summary.disposition_draft

    payload = {
        "interaction_id": str(interaction.id),
        "executive_summary": text,
        "primary_intent": intent,
        "issue_category": category,
        "disposition_draft": disposition,
    }

    await publish_workspace_frame(
        organisation_id=interaction.organisation_id,
        frame="summary.ready",
        payload=payload,
    )

    if interaction.assigned_agent_id:
        await publish_workspace_frame(
            organisation_id=interaction.organisation_id,
            agent_id=interaction.assigned_agent_id,
            frame="summary.ready",
            payload=payload,
        )

    return {"pushed": True}


async def _skip_stage(*, interaction_id, organisation_id, stage, reason) -> dict:
    """Record that a stage ran and produced nothing.

    The activities stay in the workflow so histories already running replay.
    Nothing is written for a result the platform cannot produce.
    """

    interaction = await _interaction(
        interaction_id=interaction_id, organisation_id=organisation_id
    )
    stored = await _job(interaction, stage)
    if stored is not None:
        return stored.result

    return await _save_job(interaction, stage, {"status": "skipped", "reason": reason})


async def _extraction_enabled(interaction: Interaction) -> bool:
    """The agent that took the call asked for it. Direct calls always get it."""

    from apps.voice_agents.models import VoiceSession

    if is_direct_call(interaction):
        return True

    config = await (
        VoiceSession.objects.filter(interaction=interaction)
        .exclude(voice_agent_version__isnull=True)
        .order_by("-created_at")
        .values_list("voice_agent_version__config", flat=True)
        .afirst()
    )

    return bool((config or {}).get("post_call_data_extraction"))


@atomic_core
def _store_deep(interaction: Interaction, result: dict) -> dict:
    summary = InteractionSummary.objects.filter(
        interaction=interaction, version=1
    ).first()
    if summary is not None:
        outcome = dict(summary.structured_outcome or {})
        outcome["deep"] = result
        summary.structured_outcome = outcome
        summary.save(update_fields=["structured_outcome", "updated_at"])

    return _save_job.sync(
        interaction, PostCallPipelineJob.Stage.DEEP, {"status": "completed", **result}
    )


async def extract_deep(*, interaction_id, organisation_id) -> dict:
    """Intents, entities, commitments and follow-ups, when the agent asks.

    Skipped, and nothing written, when extraction is off for the agent or no
    model is configured; a stored result is returned as is on retry.
    """

    from apps.ai_core import build_chat_model
    from apps.ai_core.chat import after_call_model_name
    from apps.interactions.services.postcall.deep_extraction import extract

    def skip(reason: str):
        return _skip_stage(
            interaction_id=interaction_id,
            organisation_id=organisation_id,
            stage=PostCallPipelineJob.Stage.DEEP,
            reason=reason,
        )

    interaction = await _interaction(
        interaction_id=interaction_id, organisation_id=organisation_id
    )
    stored = await _job(interaction, PostCallPipelineJob.Stage.DEEP)
    if stored is not None:
        return stored.result
    if not await _extraction_enabled(interaction):
        return await skip("deep_extraction_off")

    try:
        model = build_chat_model(
            model=after_call_model_name(), temperature=0, effort="low"
        )
    except LlmUnavailable:
        return await skip("deep_extraction_unavailable")

    redacted = await _job(interaction, PostCallPipelineJob.Stage.REDACTED)
    timeline = (
        redacted.result.get("timeline") if redacted else None
    ) or await _timeline(interaction)
    text = conversation_text(redact_value(timeline))
    if not text.strip():
        return await skip("no_transcript")

    try:
        async with ai_job(
            "call_details", organisation_id=interaction.organisation_id
        ) as used:
            found = await extract(model, text)
    except Exception:  # noqa: BLE001 - the rest of post-call still finishes
        logger.exception("Deep extraction failed interaction=%s", interaction.id)
        return {"status": "failed", "reason": "model_error"}

    result = await _store_deep(interaction, found.model_dump())

    await _observe(
        interaction,
        stage="deep",
        # OpenAI models call it ``model_name``, Claude ones ``model``.
        model_name=str(
            getattr(model, "model_name", None) or getattr(model, "model", "")
        ),
        token_total=total_tokens(used),
    )

    return result


async def grade_qa(*, interaction_id, organisation_id) -> dict:
    """Grade against service-v1. A failure is returned, not raised, so the
    workflow still finalises; the job row is kept only for a final grade."""

    from apps.interactions.services.postcall.grading import grade_interaction

    interaction = await _interaction(
        interaction_id=interaction_id, organisation_id=organisation_id
    )
    stored = await _job(interaction, PostCallPipelineJob.Stage.QA)
    if stored is not None and stored.result.get("status") == "final":
        return stored.result

    result = await grade_interaction(
        interaction_id=interaction_id, organisation_id=organisation_id
    )
    if result["status"] == "final":
        return await _save_job(interaction, PostCallPipelineJob.Stage.QA, result)

    return result


@atomic_core
def _store_final(interaction: Interaction) -> tuple[dict, InteractionSummary | None]:
    from apps.common.outbox import write_outbox_event

    if _mode() == "temporal":
        interaction.ai_enrichment_status = Interaction.AIEnrichmentStatus.COMPLETED
        interaction.save(update_fields=["ai_enrichment_status", "updated_at"])

    result = {"status": "completed"}
    _save_job.sync(interaction, PostCallPipelineJob.Stage.FINAL, result)
    summary = InteractionSummary.objects.filter(
        interaction=interaction, version=1
    ).first()

    write_outbox_event(
        organisation=interaction.organisation,
        aggregate_type="interaction",
        aggregate_id=interaction.id,
        event_type="interaction.ai_enrichment_completed",
        payload={
            "interaction_id": str(interaction.id),
            "summary_version": 1,
            "status": "completed",
            "source": "temporal" if _mode() == "temporal" else "celery",
        },
        correlation_id=interaction.correlation_id,
    )

    return result, summary


async def finalize_postcall(*, interaction_id, organisation_id) -> dict:
    interaction = await _interaction(
        interaction_id=interaction_id, organisation_id=organisation_id
    )
    stored = await _job(interaction, PostCallPipelineJob.Stage.FINAL)
    if stored is not None:
        return stored.result

    result, summary = await _store_final(interaction)
    await _observe(
        interaction,
        stage="final",
        model_name=summary.model_name if summary else "",
        token_total=summary.temporal_token_total if summary else 0,
    )

    return result


async def _observe(
    interaction, *, stage: str, model_name: str, token_total: int
) -> None:
    properties = {
        "organisation_id": str(interaction.organisation_id),
        "interaction_id": str(interaction.id),
        "model": model_name,
        "token_total": token_total,
        "stage": stage,
    }

    await capture_event("postcall_stage_completed", properties)
    await record_langsmith_run(
        name=f"postcall_{stage}",
        metadata=properties,
    )

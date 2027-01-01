"""What Ask Kora runs cost, and the organisation's daily budget (ASK-DEC-33).

Credits come from model tokens at ``ASSISTANT_CREDITS_PER_1K_TOKENS``. Each
finished run writes a usage row (``UsageEmissionAudit`` through the billing
outbox, metric ``assistant_tokens``). Over ``ASSISTANT_DAILY_CREDIT_CAP`` the
next runs are degraded, never refused (ASK-QA-42).
"""

import math
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.conf import settings
from django.utils import timezone

from apps.assistant.models import AssistantRun
from apps.assistant.repositories.assistant import (
    assistant_run_repository,
    assistant_voice_session_repository,
)
from apps.billing.services.lago.usage import record_usage
from apps.organisations.repositories.organisation import organisation_repository

METRIC_CODE = "assistant_tokens"


def credits_for(tokens: int) -> int:
    """Credits for ``tokens``, rounded up; a run that used a model costs at
    least one."""

    if tokens <= 0:
        return 0
    return max(1, math.ceil(tokens / 1000 * settings.ASSISTANT_CREDITS_PER_1K_TOKENS))


def _start_of_today() -> datetime:
    return datetime.combine(timezone.now().date(), time.min, tzinfo=UTC)


async def credits_spent_today(organisation_id: str) -> int:
    since = _start_of_today()
    return await assistant_run_repository.credits_since(
        organisation_id=organisation_id, since=since
    ) + await assistant_voice_session_repository.credits_since(
        organisation_id=organisation_id, since=since
    )


async def over_daily_cap(organisation_id: str) -> bool:
    cap = settings.ASSISTANT_DAILY_CREDIT_CAP
    return bool(cap) and await credits_spent_today(organisation_id) >= cap


def voice_credits_for(seconds: int, *, dictation: bool = False) -> int:
    """Credits for ``seconds`` of voice, rounded up; a session that ran at all
    costs at least one. Dictation is speech-to-text only, a quarter of the rate."""

    if seconds <= 0:
        return 0

    rate = settings.ASSISTANT_CREDITS_PER_VOICE_MINUTE / (4 if dictation else 1)
    return max(1, math.ceil(seconds / 60 * rate))


async def record_voice_usage(session) -> None:
    """The billing usage row for a finished voice session (idempotent on its id)."""

    if not session.credits:
        return

    organisation = await organisation_repository.aget(id=session.organisation_id)
    await record_usage(
        organisation=organisation,
        metric_code=METRIC_CODE,
        properties={
            "source": "assistant_voice",
            "user_id": str(session.user_id),
            "mode": session.mode,
            "seconds": session.seconds,
            "credits": session.credits,
        },
        idempotency_key=f"{METRIC_CODE}_voice_{session.id}",
        aggregate_id=session.id,
        ref=str(session.id),
    )


async def record_run_usage(run: AssistantRun) -> None:
    """The billing usage row for a finished run (idempotent on the run id)."""

    if not run.credits:
        return

    organisation = await organisation_repository.aget(id=run.organisation_id)
    await record_usage(
        organisation=organisation,
        metric_code=METRIC_CODE,
        properties={
            "source": "assistant",
            "user_id": str(run.user_id),
            "thread_id": str(run.thread_id),
            "run_id": str(run.id),
            "input_tokens": run.input_tokens,
            "output_tokens": run.output_tokens,
            "credits": run.credits,
        },
        idempotency_key=f"{METRIC_CODE}_{run.id}",
        aggregate_id=run.id,
        ref=str(run.id),
    )


async def credits_by_day(organisation_id, *, days: int, zone: str) -> dict:
    """Ask Kora credits per day for the last ``days`` days, every day listed
    (zero when nothing ran), for billing (AK09)."""

    tz = ZoneInfo(zone or "UTC")
    today = timezone.now().astimezone(tz).date()
    first = today - timedelta(days=days - 1)
    rows = await assistant_run_repository.credits_by_day(
        organisation_id=organisation_id,
        since=datetime.combine(first, time.min, tzinfo=tz),
        zone=zone or "UTC",
    )

    spent = {row["day"]: row["credits"] for row in rows}
    series = [
        {"day": day.isoformat(), "credits": spent.get(day, 0)}
        for day in (first + timedelta(days=n) for n in range(days))
    ]

    return {"days": series, "total": sum(item["credits"] for item in series)}


async def record_insight_usage(digest, *, tokens: int, source: str) -> None:
    """The billing usage row for a daily insights run (AK10, ASK-DI-50),
    idempotent on the digest and its build time."""

    organisation = await organisation_repository.aget(id=digest.organisation_id)
    key = f"{METRIC_CODE}_insight_{digest.id}_{digest.generated_at:%Y%m%dT%H%M%S}"
    await record_usage(
        organisation=organisation,
        metric_code=METRIC_CODE,
        properties={
            "source": source,
            "digest_id": str(digest.id),
            "date": digest.date.isoformat(),
            "tokens": tokens,
            "credits": digest.run_cost_credits,
        },
        idempotency_key=key,
        aggregate_id=digest.id,
        ref=str(digest.id),
    )

"""What Ask Kora runs cost, and the organisation's daily budget (ASK-DEC-33).

Credits come from model tokens at ``ASSISTANT_CREDITS_PER_1K_TOKENS``. Each
finished run writes a usage row (``UsageEmissionAudit`` through the billing
outbox, metric ``assistant_tokens``). Over ``ASSISTANT_DAILY_CREDIT_CAP`` the
next runs are degraded, never refused (ASK-QA-42).
"""

import math
from datetime import UTC, datetime, time

from django.conf import settings
from django.utils import timezone

from apps.assistant.models import AssistantRun
from apps.assistant.repositories.assistant import assistant_run_repository
from apps.billing.services.usage import record_usage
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
    return await assistant_run_repository.credits_since(
        organisation_id=organisation_id, since=_start_of_today()
    )


async def over_daily_cap(organisation_id: str) -> bool:
    cap = settings.ASSISTANT_DAILY_CREDIT_CAP
    return bool(cap) and await credits_spent_today(organisation_id) >= cap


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

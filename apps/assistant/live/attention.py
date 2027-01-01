"""Which live conversations need attention now (ASK-CI-43, 44).

Each live row from the floor gets its risk signals (see ``risk``) from what is
known this moment: its recent lines, its rolling summary, its failed tool
calls, how long it has waited or run, and the organisation's typical handle
time. Rows are ranked by the sum of their signals' weights.
"""

import asyncio
import statistics
from datetime import datetime, timedelta
from typing import Any

from django.db.models import Count
from django.utils import timezone

from apps.assistant.live import lines, summary
from apps.assistant.live.risk import signals
from apps.interactions.analytics.metrics import FINISHED
from apps.interactions.models import Interaction

TYPICAL_DAYS = 7
TYPICAL_SAMPLE = 500
LINES_CHECKED = 20


async def typical_seconds(organisation_id) -> float | None:
    """Median handle time of conversations finished in the last week."""

    since = timezone.now() - timedelta(days=TYPICAL_DAYS)
    durations = [
        (ended - answered).total_seconds()
        async for ended, answered in Interaction.objects.filter(
            organisation_id=organisation_id,
            status__in=FINISHED,
            ended_at__gte=since,
            answered_at__isnull=False,
            is_simulation=False,
        )
        .order_by("-ended_at")
        .values_list("ended_at", "answered_at")[:TYPICAL_SAMPLE]
        if ended and answered and ended >= answered
    ]
    return statistics.median(durations) if durations else None


async def failed_tool_counts(interaction_ids: list[str]) -> dict[str, int]:
    from apps.voice_agents.models import VoiceToolInvocation

    counts = (
        VoiceToolInvocation.objects.filter(
            interaction_id__in=interaction_ids,
            status=VoiceToolInvocation.Status.FAILED,
        )
        .values("interaction_id")
        .annotate(failed=Count("id"))
    )
    return {str(row["interaction_id"]): row["failed"] async for row in counts}


def elapsed_seconds(started_at: str | datetime | None) -> float | None:
    if not started_at:
        return None
    if isinstance(started_at, str):
        started_at = datetime.fromisoformat(started_at)

    return max(0.0, (timezone.now() - started_at).total_seconds())


async def with_signals(
    row: dict[str, Any],
    *,
    failed_tools: int,
    typical: float | None,
    wait_limit: float | None,
) -> dict[str, Any]:
    interaction_id = row["interaction_id"]
    recent = await asyncio.to_thread(lines.recent, interaction_id, LINES_CHECKED)
    state = await asyncio.to_thread(summary.current, interaction_id)
    found = signals(
        handled_by=row["handled_by"],
        elapsed_seconds=elapsed_seconds(row.get("started_at")),
        lines=recent,
        summary=state,
        failed_tools=failed_tools,
        typical_seconds=typical,
        wait_limit_seconds=wait_limit,
    )

    return row | {
        "elapsed_seconds": elapsed_seconds(row.get("started_at")),
        "summary": state,
        "signals": [
            {"key": s.key, "reason": s.reason, "weight": s.weight} for s in found
        ],
        "attention": sum(s.weight for s in found),
    }


async def rank(
    organisation_id, live: list[dict[str, Any]], queues: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """The live rows with their signals, those needing attention first."""

    typical = await typical_seconds(organisation_id)
    failed = await failed_tool_counts([row["interaction_id"] for row in live])
    wait_limits = {queue["name"]: queue.get("target_wait_seconds") for queue in queues}
    rows = [
        await with_signals(
            row,
            failed_tools=failed.get(row["interaction_id"], 0),
            typical=typical,
            wait_limit=wait_limits.get(row.get("queue")),
        )
        for row in live
        if not row.get("is_simulation")
    ]

    return sorted(rows, key=lambda row: row["attention"], reverse=True)

"""Queues where more callers gave up than on the same weekday before, with
the worst hour."""

from apps.assistant.insights.candidate import MIN_VOLUME, Candidate, Window
from apps.assistant.insights.detectors.common import day_label, pct, same_weekdays
from apps.assistant.insights.stats import robust_z, usual
from apps.interactions.analytics import breakdown

MIN_POINTS = 5.0


async def _by_queue(window: Window, frm, to) -> dict[str, dict]:
    rows = await breakdown.grouped(
        window.organisation_id, frm, to, group_by="queue", timezone=window.zone
    )
    return {row["key"]: row for row in rows if row["key"] != breakdown.NONE}


async def detect(window: Window) -> list[Candidate]:
    """Queues where more callers gave up than usual for this weekday.

    Quiet queues are skipped, since one lost caller would look like a crisis. The
    worst hour is added when there is one, so the reader knows where to look.
    """

    today = await _by_queue(window, window.frm, window.to)
    past = [await _by_queue(window, frm, to) for frm, to in same_weekdays(window)]
    found = []
    for queue_id, row in today.items():
        if window.queue_ids and queue_id not in window.queue_ids:
            continue

        value = row["abandoned_rate"]
        if value is None or row["finished"] < MIN_VOLUME:
            continue

        baseline = [
            day[queue_id]["abandoned_rate"]
            for day in past
            if queue_id in day and day[queue_id]["abandoned_rate"] is not None
        ]
        if len(baseline) < 2:
            continue

        normal = usual(baseline)
        change = value - normal
        z = robust_z(value, baseline, 2.0)
        if change < MIN_POINTS or z < window.threshold("queue_health"):
            continue

        peak = await _worst_hour(window, queue_id)
        drivers = []

        if peak:
            drivers.append(
                {
                    "text": (
                        f"Worst hour {peak['label']}: {pct(peak['abandoned_rate'])} "
                        f"of {peak['finished']} gave up."
                    ),
                    "evidence": {"queue_id": queue_id, "hour": peak["label"]},
                }
            )

        found.append(
            Candidate(
                kind="queue_health",
                key=queue_id,
                severity="high" if change >= 3 * MIN_POINTS else "medium",
                headline=f"{row['label']}: more callers gave up",
                summary=(
                    f"{pct(value)} of {row['finished']:,} conversations in "
                    f"{row['label']} were abandoned on {day_label(window)}, against "
                    f"a usual {pct(normal)}."
                ),
                figures={
                    "metric": "abandoned_rate",
                    "label": "Abandonment",
                    "queue": row["label"],
                    "current": value,
                    "usual": round(normal, 1),
                    "change": round(change, 1),
                    "unit": "pts",
                    "conversations": row["finished"],
                },
                drivers=drivers,
                actions=[
                    {
                        "text": "Check who was on the queue at the peak",
                        "question": _staffing_question(row["label"], peak, window),
                    }
                ],
                impact=row["finished"] * change / 100,
                z=round(z, 2),
            )
        )

    return found


def _staffing_question(queue: str, peak: dict | None, window: Window) -> str:
    when = f" at {peak['label']}" if peak else ""
    return f"Who was available for {queue}{when} on {day_label(window)}?"


async def _worst_hour(window: Window, queue_id: str) -> dict | None:
    hours = await breakdown.grouped(
        window.organisation_id,
        window.frm,
        window.to,
        group_by="hour",
        timezone=window.zone,
        queue_id=queue_id,
    )

    busy = [row for row in hours if row["finished"] >= 5 and row["abandoned_rate"]]
    return max(busy, key=lambda row: row["abandoned_rate"], default=None)

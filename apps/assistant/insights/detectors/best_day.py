"""Good news: the best AI resolution rate in 30 days (ASK-INS-14)."""

from datetime import timedelta

from apps.assistant.insights.candidate import MIN_VOLUME, Candidate, Window
from apps.assistant.insights.detectors.common import day_label, pct
from apps.interactions.analytics import breakdown

DAYS = 30


async def detect(window: Window) -> list[Candidate]:
    """Good news: the day beat every earlier day for AI resolution.

    Needs at least seven other days with enough conversations, so a quiet or new
    organisation is not told that every day is its best.
    """

    days = await breakdown.grouped(
        window.organisation_id,
        window.frm - timedelta(days=DAYS - 1),
        window.to,
        group_by="day",
        timezone=window.zone,
        **window.flags(),
    )

    enough = [
        day
        for day in days
        if day["finished"] >= MIN_VOLUME and day["ai_resolved_rate"] is not None
    ]

    today = next((day for day in enough if day["key"] == window.day.isoformat()), None)
    earlier = [day for day in enough if day["key"] != window.day.isoformat()]
    if today is None or len(earlier) < 7:
        return []

    best = max(day["ai_resolved_rate"] for day in earlier)
    if today["ai_resolved_rate"] <= best:
        return []

    return [
        Candidate(
            kind="best_day",
            key="ai_resolved_rate",
            severity="info",
            positive=True,
            headline=f"Best AI resolution in {DAYS} days",
            summary=(
                f"AI resolved {pct(today['ai_resolved_rate'])} of "
                f"{today['finished']:,} finished conversations on "
                f"{day_label(window)}; the best day before was {pct(best)}."
            ),
            figures={
                "metric": "ai_resolved_rate",
                "label": "AI resolution rate",
                "current": today["ai_resolved_rate"],
                "usual": best,
                "change": round(today["ai_resolved_rate"] - best, 1),
                "unit": "pts",
                "series": [day["ai_resolved_rate"] for day in enough],
            },
            actions=[
                {
                    "text": "See what went well",
                    "question": f"What went well on {day_label(window)}?",
                }
            ],
            impact=today["finished"] * 0.1,
            z=0.0,
        )
    ]

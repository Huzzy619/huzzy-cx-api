"""Key figures against the same weekday in the previous four weeks:
escalation, AI resolution, abandonment, handle time and volume."""

from apps.assistant.insights.candidate import MIN_VOLUME, Candidate, Window
from apps.assistant.insights.detectors.common import day_label, pct, same_weekdays
from apps.assistant.insights.stats import robust_z, usual
from apps.interactions.analytics import metrics

# metric: (label, worse when it goes "up" or "down", smallest change that
# matters, smallest spread to assume, unit)
METRICS = {
    "escalated_rate": ("Escalation rate", "up", 5.0, 2.0, " pts"),
    "ai_resolved_rate": ("AI resolution rate", "down", 5.0, 2.0, " pts"),
    "abandoned_rate": ("Abandonment rate", "up", 5.0, 2.0, " pts"),
    "avg_handle_seconds": ("Average handle time", "up", 30.0, 15.0, "s"),
}


async def detect(window: Window) -> list[Candidate]:
    """Metrics that got worse than on the same weekday in recent weeks.

    Comparing like weekdays avoids a false alarm every Monday. A change must be big
    enough to matter and unusual enough to trust. Improvements are skipped here.
    """

    flags = window.flags()
    today = await metrics.summary(
        window.organisation_id, window.frm, window.to, **flags
    )
    past = [
        await metrics.summary(window.organisation_id, frm, to, **flags)
        for frm, to in same_weekdays(window)
    ]
    found: list[Candidate] = []

    if today["finished"] >= MIN_VOLUME:
        for key, (label, worse, minimum, floor, unit) in METRICS.items():
            value = today.get(key)
            baseline = [day[key] for day in past if day.get(key) is not None]
            if value is None or len(baseline) < 2:
                continue

            normal = usual(baseline)
            change = value - normal
            z = robust_z(value, baseline, floor)
            if abs(change) < minimum or abs(z) < window.threshold("metric_shift"):
                continue

            bad = (change > 0) == (worse == "up")
            if not bad:
                continue  # good news is best_day's job, so it stays under half

            found.append(
                _candidate(
                    window, key, label, value, normal, change, z, unit, today, past
                )
            )

    found.extend(_volume(window, today, past))
    return found


def _show(key: str, value: float) -> str:
    return f"{value:.0f}s" if key == "avg_handle_seconds" else pct(value)


def _candidate(
    window, key, label, value, normal, change, z, unit, today, past
) -> Candidate:
    word = "up" if change > 0 else "down"
    severity = "high" if abs(z) >= 2 * window.threshold("metric_shift") else "medium"
    return Candidate(
        kind="metric_shift",
        key=key,
        severity=severity,
        headline=f"{label} {word} on {day_label(window)}",
        summary=(
            f"{label} was {_show(key, value)} against a usual {_show(key, normal)} "
            f"on the same weekday ({change:+.1f}{unit}), across "
            f"{today['finished']:,} finished conversations."
        ),
        figures={
            "metric": key,
            "label": label,
            "current": value,
            "usual": round(normal, 1),
            "change": round(change, 1),
            "unit": unit.strip(),
            "conversations": today["finished"],
            "series": [day.get(key) for day in reversed(past)] + [value],
        },
        actions=[
            {
                "text": "See which conversations drove it",
                "question": (
                    f"Why did the {label.lower()} change on {day_label(window)}?"
                ),
            }
        ],
        impact=today["finished"] * abs(change) / 100
        if unit.strip() == "pts"
        else today["finished"],
        z=round(z, 2),
    )


def _volume(window: Window, today: dict, past: list[dict]) -> list[Candidate]:
    """Many more or fewer conversations than on the same weekday in recent weeks.

    Both directions are reported, since a sudden drop can mean the lines are down.
    """

    baseline = [day["conversations"] for day in past]
    value = today["conversations"]
    if len(baseline) < 2 or max(value, max(baseline)) < MIN_VOLUME:
        return []

    normal = usual(baseline)
    change = value - normal
    z = robust_z(value, baseline, max(5.0, normal * 0.1))
    if abs(change) < max(20, normal * 0.2) or abs(z) < window.threshold("metric_shift"):
        return []

    word = "more" if change > 0 else "fewer"
    return [
        Candidate(
            kind="metric_shift",
            key="conversations",
            severity="medium",
            headline=f"{abs(change):,.0f} {word} conversations than usual",
            summary=(
                f"{value:,} conversations on {day_label(window)} against a usual "
                f"{normal:,.0f} on the same weekday."
            ),
            figures={
                "metric": "conversations",
                "label": "Conversations",
                "current": value,
                "usual": round(normal),
                "change": round(change),
                "unit": "",
                "series": [day["conversations"] for day in reversed(past)] + [value],
            },
            actions=[
                {
                    "text": "Check staffing for the busy hours",
                    "question": f"Which hours were busiest on {day_label(window)}?",
                }
            ],
            impact=abs(change),
            z=round(z, 2),
        )
    ]

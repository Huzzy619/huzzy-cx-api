"""Escalation reasons rising against the same weekday in the previous four
weeks. A spike inside an escalation-rate shift becomes that card's driver
(``scoring``)."""

from apps.assistant.insights.candidate import Candidate, Window
from apps.assistant.insights.detectors.common import day_label, same_weekdays
from apps.assistant.insights.stats import robust_z, usual
from apps.interactions.analytics import metrics

# Fewer extra escalations than this is noise, whatever the z.
MIN_EXTRA = 10


async def detect(window: Window) -> list[Candidate]:
    """Reasons for handing over to a person that came up more than usual.

    A reason that never appeared before counts as zero in the past, so new ones are
    found.
    """

    flags = window.flags()
    today = await metrics.escalation_reasons(
        window.organisation_id, window.frm, window.to, **flags
    )

    past = [
        {
            row["key"]: row["count"]
            for row in await metrics.escalation_reasons(
                window.organisation_id, frm, to, **flags
            )
        }
        for frm, to in same_weekdays(window)
    ]

    found = []
    for row in today:
        baseline = [float(day.get(row["key"], 0)) for day in past]
        normal = usual(baseline)
        extra = row["count"] - normal
        z = robust_z(row["count"], baseline, 2.0)
        if extra < MIN_EXTRA or z < window.threshold("reason_spike"):
            continue

        found.append(
            Candidate(
                kind="reason_spike",
                key=row["key"],
                severity="high" if extra >= 3 * MIN_EXTRA else "medium",
                headline=f"More escalations for “{row['label']}”",
                summary=(
                    f"{row['count']:,} conversations escalated for “{row['label']}” "
                    f"on {day_label(window)}, against a usual {normal:,.0f}."
                ),
                figures={
                    "reason": row["key"],
                    "label": row["label"],
                    "current": row["count"],
                    "usual": round(normal),
                    "change": round(extra),
                    "series": [day.get(row["key"], 0) for day in reversed(past)]
                    + [row["count"]],
                },
                drivers=[
                    {
                        "text": f"Example: “{row['example']}”"
                        if row["example"]
                        else "",
                        "evidence": {"interaction_ids": row["interaction_ids"]},
                    }
                ]
                if row["example"]
                else [],
                actions=[
                    {
                        "text": "Review sample conversations",
                        "question": (
                            f"Show me conversations escalated for {row['label']} "
                            f"on {day_label(window)}"
                        ),
                    }
                ],
                impact=extra,
                z=round(z, 2),
            )
        )

    return found

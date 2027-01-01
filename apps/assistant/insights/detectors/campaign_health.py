"""Running campaigns whose connect rate fell, or whose opt-outs rose,
against the campaign's own earlier days."""

from apps.assistant.insights.candidate import MIN_VOLUME, Candidate, Window
from apps.assistant.insights.detectors.common import day_label, pct
from apps.assistant.insights.stats import robust_z, usual
from apps.campaigns.models import CampaignMetric

MIN_POINTS = 5.0


def _rate(part: int, whole: int) -> float | None:
    return round(part / whole * 100, 1) if whole else None


async def detect(window: Window) -> list[Candidate]:
    today = CampaignMetric.objects.filter(
        organisation_id=window.organisation_id, period_start=window.day
    ).select_related("campaign")
    found = []
    async for row in today:
        if row.dialed_count < MIN_VOLUME:
            continue

        history = [
            past
            async for past in CampaignMetric.objects.filter(
                campaign_id=row.campaign_id, period_start__lt=window.day
            ).order_by("-period_start")[:14]
            if past.dialed_count >= 10
        ]
        if len(history) < 3:
            continue

        candidate = _check(window, row, history)
        if candidate is not None:
            found.append(candidate)

    return found


def _check(window: Window, row, history) -> Candidate | None:
    """Whether a campaign connects much less, or gets many more opt-outs, than usual.

    A change must be large in points and also unusual for this campaign. The
    connect rate is checked first, and at most one finding is returned.
    """

    name = row.campaign.name
    connect = _rate(row.connected_count, row.dialed_count) or 0.0
    connects = [_rate(p.connected_count, p.dialed_count) or 0.0 for p in history]
    optout = _rate(row.opted_out_count, row.dialed_count) or 0.0
    optouts = [_rate(p.opted_out_count, p.dialed_count) or 0.0 for p in history]
    threshold = window.threshold("campaign_health")
    drop = usual(connects) - connect
    rise = optout - usual(optouts)

    if drop >= MIN_POINTS and -robust_z(connect, connects, 2.0) >= threshold:
        metric, label, value, normal, change = (
            "connect_rate",
            "Connect rate",
            connect,
            usual(connects),
            -drop,
        )
    elif rise >= 2.0 and robust_z(optout, optouts, 0.5) >= threshold:
        metric, label, value, normal, change = (
            "opt_out_rate",
            "Opt-outs",
            optout,
            usual(optouts),
            rise,
        )
    else:
        return None

    return Candidate(
        kind="campaign_health",
        key=f"{row.campaign_id}:{metric}",
        severity="medium",
        headline=f"{name}: {label.lower()} {'down' if change < 0 else 'up'}",
        summary=(
            f"{label} was {pct(value)} of {row.dialed_count:,} calls on "
            f"{day_label(window)}, against a usual {pct(normal)} for this campaign."
        ),
        figures={
            "metric": metric,
            "label": label,
            "campaign": name,
            "current": value,
            "usual": round(normal, 1),
            "change": round(change, 1),
            "unit": "pts",
            "dialed": row.dialed_count,
        },
        actions=[
            {
                "text": "Look at the campaign's calls",
                "question": f"How did the {name} campaign do on {day_label(window)}?",
            }
        ],
        impact=row.dialed_count * abs(change) / 100,
        z=round(abs(change) / MIN_POINTS * 2.5, 2),
    )

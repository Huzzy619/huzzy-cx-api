"""Credits spent yesterday against the previous 14 days, and how soon the
balance runs out at that rate."""

from datetime import timedelta

from django.db.models import Sum

from apps.assistant.insights.candidate import Candidate, Window
from apps.assistant.insights.detectors.common import day_label
from apps.assistant.insights.stats import robust_z, usual
from apps.billing.models import CreditLedgerEntry, OrgCreditWallet

DAYS = 14
# Fewer credits than this a day isn't worth a card.
MIN_CREDITS = 50
# A balance that lasts fewer days than this is a warning on its own.
RUN_OUT_DAYS = 14


async def _spent(window: Window, frm, to) -> int:
    totals = await CreditLedgerEntry.objects.filter(
        organisation_id=window.organisation_id,
        created_at__gte=frm,
        created_at__lt=to,
        delta__lt=0,
    ).aaggregate(spent=Sum("delta"))
    return -(totals["spent"] or 0)


async def detect(window: Window) -> list[Candidate]:
    """Spending jumped, or the credits will run out soon.

    The run-out date uses the higher of today's and the usual spend, so it errs on
    the early side. Running out soon is the more severe of the two.
    """

    today = await _spent(window, window.frm, window.to)

    past = [
        float(
            await _spent(
                window,
                window.frm - timedelta(days=n),
                window.to - timedelta(days=n),
            )
        )
        for n in range(1, DAYS + 1)
    ]

    wallet = await OrgCreditWallet.objects.filter(
        organisation_id=window.organisation_id
    ).afirst()
    balance = wallet.balance if wallet else 0
    normal = usual(past)
    rate = max(today, normal)
    days_left = int(balance / rate) if rate else None
    z = robust_z(today, past, max(10.0, normal * 0.1))
    rising = today >= MIN_CREDITS and today - normal >= max(MIN_CREDITS, normal * 0.3)
    jump = rising and z >= window.threshold("cost_trend")
    soon = days_left is not None and days_left <= RUN_OUT_DAYS and today >= MIN_CREDITS
    if not (jump or soon):
        return []

    run_out = (
        (window.to + timedelta(days=days_left)).date().isoformat()
        if days_left is not None
        else None
    )

    headline = (
        f"Credit spending up on {day_label(window)}"
        if jump
        else f"Credits run out in about {days_left} days"
    )

    return [
        Candidate(
            kind="cost_trend",
            key="credits",
            severity="high" if soon else "medium",
            headline=headline,
            summary=(
                f"{today:,} credits used on {day_label(window)} against a usual "
                f"{normal:,.0f} a day. The balance of {balance:,} lasts about "
                f"{days_left} days at that rate."
                if days_left is not None
                else f"{today:,} credits used on {day_label(window)}."
            ),
            figures={
                "metric": "credits",
                "label": "Credits used",
                "current": today,
                "usual": round(normal),
                "change": round(today - normal),
                "unit": "credits",
                "balance": balance,
                "days_left": days_left,
                "run_out_date": run_out,
                "series": list(reversed(past)) + [today],
            },
            actions=[
                {
                    "text": "See what used the credits",
                    "question": f"What used our credits on {day_label(window)}?",
                },
                {
                    "text": "Request a top-up",
                    "question": "Request a credit top-up",
                    "plan": True,
                },
            ],
            impact=today,
            z=round(z, 2),
        )
    ]

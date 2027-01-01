"""Feedback tunes each detector (ASK-DI-40).

Over the last 14 days, a detector whose cards were mostly marked not useful
gets a stricter threshold, one step; one that was found useful but rarely
fires gets a looser one. Steps stay within ±2 and change at most once every
14 days, and each change keeps a note the settings screen shows.
"""

from datetime import date, timedelta

from django.utils import timezone

from apps.assistant.insights.candidate import KINDS
from apps.assistant.models import InsightConfig
from apps.assistant.repositories.insights import insight_feedback_repository

DAYS = 14
MAX_STEPS = 2
# Fewer votes than this say nothing.
MIN_VOTES = 3
# "Rarely fires": this many cards or fewer in the period.
RARE = 3


def _note(kind: str, stricter: bool) -> str:
    label = KINDS[kind]["label"].lower()

    if stricter:
        return (
            f"Kora is showing fewer “{label}” cards because they were often "
            "marked not useful."
        )

    return f"Kora is showing more “{label}” cards because people found them useful."


def next_steps(current: int, shown: int, useful: int, not_useful: int) -> int:
    """The new step count for one detector."""

    votes = useful + not_useful
    if votes < MIN_VOTES:
        return current
    if not_useful / votes > 0.5:
        return min(current + 1, MAX_STEPS)
    if useful / votes >= 0.8 and shown <= RARE:
        return max(current - 1, -MAX_STEPS)

    return current


async def adjust(config: InsightConfig) -> dict:
    """Update ``config.adjustments`` from recent feedback; returns them."""

    now = timezone.now()
    rates = await insight_feedback_repository.rates(
        organisation_id=config.organisation_id, since=now - timedelta(days=DAYS)
    )
    adjustments = dict(config.adjustments or {})
    changed = False
    for kind, row in rates.items():
        entry = dict(adjustments.get(kind) or {})
        last = entry.get("changed_on")
        if last and (now.date() - date.fromisoformat(last)).days < DAYS:
            continue

        current = int(entry.get("steps", 0))
        steps = next_steps(current, row["shown"], row["useful"], row["not_useful"])
        if steps == current:
            continue

        adjustments[kind] = {
            "steps": steps,
            "note": _note(kind, steps > current) if steps else "",
            "changed_on": now.date().isoformat(),
        }

        changed = True

    if changed:
        config.adjustments = adjustments
        await config.asave(update_fields=["adjustments", "updated_at"])

    return adjustments

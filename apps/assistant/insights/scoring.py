"""Rank, merge and cap the candidates (ASK-DI-12)."""

import math

from apps.assistant.insights.candidate import Candidate

SEVERITY_WEIGHT = {"high": 3.0, "medium": 2.0, "info": 1.0}
# The same finding as yesterday counts for less.
REPEAT_FACTOR = 0.5


def score(candidate: Candidate, yesterday: set[str]) -> float:
    novelty = REPEAT_FACTOR if candidate.fingerprint in yesterday else 1.0
    impact = 1.0 + math.log10(1.0 + max(candidate.impact, 0.0))
    return SEVERITY_WEIGHT.get(candidate.severity, 1.0) * impact * novelty


def merge(candidates: list[Candidate]) -> list[Candidate]:
    """A reason spike while the escalation rate moved is that card's likely
    driver, not a card of its own."""

    shift = next(
        (
            c
            for c in candidates
            if c.kind == "metric_shift" and c.key == "escalated_rate"
        ),
        None,
    )
    if shift is None:
        return candidates

    kept = []
    for candidate in candidates:
        if candidate.kind == "reason_spike":
            figures = candidate.figures
            shift.drivers.append(
                {
                    "text": (
                        f"“{figures['label']}” escalations: {figures['current']:,} "
                        f"against a usual {figures['usual']:,}."
                    ),
                    "evidence": {"reason": figures["reason"]}
                    | (candidate.drivers[0]["evidence"] if candidate.drivers else {}),
                }
            )

            continue

        kept.append(candidate)

    return kept


def rank(
    candidates: list[Candidate], *, max_items: int, yesterday: set[str]
) -> list[Candidate]:
    """The best ``max_items``, never more good news than bad (ASK-INS-14);
    on a day with no bad news, one good card."""

    ordered = sorted(merge(candidates), key=lambda c: -score(c, yesterday))
    problems = [c for c in ordered if not c.positive]
    good = [c for c in ordered if c.positive]
    allowed_good = max(1, len(problems[:max_items]) // 2) if problems else 1
    picked = problems[:max_items] + good[:allowed_good]
    picked = sorted(picked, key=lambda c: -score(c, yesterday))[:max_items]

    return picked

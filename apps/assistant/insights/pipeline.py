"""Build one organisation's digest for one day (ASK-DI-01, 10–22).

Detect (rules) → rank → explain (a model, checked) → save. Building the same
day twice is a no-op unless forced, so a retried workflow never doubles it.
"""

import asyncio
import logging
from collections.abc import Callable
from datetime import date, datetime, time, timedelta
from itertools import batched
from typing import Any
from zoneinfo import ZoneInfo

from django.utils import timezone

from apps.assistant.insights import narrative, scoring
from apps.assistant.insights.candidate import KINDS, Candidate, Window
from apps.assistant.insights.detectors import DETECTORS
from apps.assistant.models import DailyInsight, InsightConfig, InsightItem
from apps.assistant.repositories.insights import (
    daily_insight_repository,
    insight_config_repository,
)
from apps.assistant.services.runs import metering
from apps.organisations.repositories.organisation import organisation_repository

logger = logging.getLogger(__name__)

# Hard cap on model tokens for one digest (ASK-DI-50).
TOKEN_CAP = 120_000
EXPLAINED_AT_ONCE = 4
USAGE_SOURCE = "assistant_insights"


def zone_of(config: InsightConfig, organisation) -> str:
    return config.timezone or organisation.default_timezone or "UTC"


def window_for(config: InsightConfig, organisation, day: date) -> Window:
    """``day`` from local midnight to midnight."""

    zone = zone_of(config, organisation)
    frm = datetime.combine(day, time.min, tzinfo=ZoneInfo(zone))
    return Window(
        organisation_id=str(config.organisation_id),
        day=day,
        frm=frm,
        to=frm + timedelta(days=1),
        zone=zone,
        sensitivity=config.sensitivity,
        adjustments=config.adjustments or {},
        channels=tuple(config.channels or ()),
        queue_ids=tuple(config.queue_ids or ()),
    )


def covered_day(config: InsightConfig, organisation, now: datetime | None = None):
    """The day a digest run now covers: yesterday, locally (ASK-INS-31)."""

    local = (now or timezone.now()).astimezone(ZoneInfo(zone_of(config, organisation)))
    return local.date() - timedelta(days=1)


def headline(day: date, items: list) -> str:
    """The digest's one sentence, from its cards (ASK-DI-22). Built from
    the cards a viewer sees, so it never names one they can't."""

    label = f"{day:%a %d %b}"
    problems = [i for i in items if not i.positive]

    if not items:
        return f"A steady day: nothing stood out on {label}."
    if not problems:
        return f"Good news from {label}: {items[0].headline}."

    others = len(problems) - 1
    more = f", and {others} more to look at" if others else ""

    return f"{label}: {problems[0].headline}{more}."


async def detect(window: Window, focus: list[str]) -> list[Candidate]:
    found: list[Candidate] = []
    for kind in focus:
        try:
            found.extend(await DETECTORS[kind](window))
        except Exception:
            # One detector failing leaves the others' cards (ASK-DI-03).
            logger.warning(
                "Insight detector failed", extra={"kind": kind}, exc_info=True
            )

    return found


async def build_digest(
    organisation_id,
    day: date | None = None,
    *,
    preview: bool = False,
    force: bool = False,
    model_factory: Callable[[], Any] | None = None,
) -> DailyInsight | None:
    """Build and save the digest. None when it was already built."""

    config = await insight_config_repository.for_organisation(organisation_id)
    organisation = await organisation_repository.aget(id=organisation_id)
    day = day or covered_day(config, organisation)
    window = window_for(config, organisation, day)
    digest = await daily_insight_repository.claim(
        organisation_id=organisation_id,
        day=day,
        preview=preview,
        frm=window.frm,
        to=window.to,
        force=force,
    )
    if digest is None:
        return None

    try:
        await _build(digest, config, window, model_factory)
    except Exception as error:
        logger.exception(
            "Daily insights failed", extra={"organisation": str(organisation_id)}
        )
        await daily_insight_repository.finish(
            digest, status=DailyInsight.Status.FAILED, error=str(error)[:500]
        )

    return digest


async def _build(digest, config, window, model_factory) -> None:
    """Find, rank and explain the day's insights, then save them.

    Explanations are written a few at a time and stop once the token cap is
    reached. The rest get plain wording, so the digest is always complete. Items
    that were also in yesterday's digest are ranked with that in mind. A preview
    does not clear old digests.
    """

    focus = [kind for kind in (config.focus or KINDS) if kind in DETECTORS]
    found = await detect(window, focus)
    yesterday = await daily_insight_repository.fingerprints(
        organisation_id=window.organisation_id, day=window.day - timedelta(days=1)
    )
    picked = scoring.rank(
        found, max_items=max(3, min(config.max_items, 10)), yesterday=yesterday
    )
    can_explain = not await metering.over_daily_cap(window.organisation_id)
    tokens = 0
    explained_all = True
    items: list[InsightItem] = []
    # A few at a time: quicker than one by one, and the cap still stops the rest.
    for group in batched(picked, EXPLAINED_AT_ONCE, strict=False):
        if can_explain and tokens < TOKEN_CAP:
            texts = await asyncio.gather(
                *(narrative.explain(c, model_factory=model_factory) for c in group)
            )
        else:
            texts = [narrative.Explained(narrative.plain(c), False) for c in group]

        for candidate, written in zip(group, texts, strict=True):
            tokens += written.tokens
            explained_all = explained_all and written.explained
            items.append(_item(len(items) + 1, candidate, written.text))

    credits = metering.credits_for(tokens)
    await daily_insight_repository.save_items(
        digest,
        items,
        status=DailyInsight.Status.READY,
        headline=headline(window.day, items)[:300],
        explained=explained_all,
        generated_at=timezone.now(),
        run_cost_credits=credits,
    )

    if credits:
        await metering.record_insight_usage(digest, tokens=tokens, source=USAGE_SOURCE)

    if not digest.preview:
        await daily_insight_repository.prune(
            organisation_id=window.organisation_id, today=window.day
        )


def _item(rank: int, candidate: Candidate, text: dict) -> InsightItem:
    return InsightItem(
        rank=rank,
        kind=candidate.kind,
        severity=candidate.severity,
        positive=candidate.positive,
        headline=text["headline"][:120],
        summary=text["summary"],
        drivers=text["drivers"],
        actions=text["actions"],
        figures=candidate.figures,
        required_permissions=candidate.permissions,
        fingerprint=candidate.fingerprint,
    )


def is_due(config: InsightConfig, organisation, now: datetime) -> bool:
    """Whether the organisation's run time has come today (local)."""

    local = now.astimezone(ZoneInfo(zone_of(config, organisation)))
    if config.days == InsightConfig.Days.WEEKDAYS and local.weekday() >= 5:
        return False

    return local.time() >= config.run_at_local


__all__ = ["build_digest", "covered_day", "headline", "is_due"]

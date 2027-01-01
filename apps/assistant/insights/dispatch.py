"""Start each organisation's digest at its local time (ASK-DI-01).

A beat task calls ``dispatch_due`` every 15 minutes. An organisation is due
once its run time has passed today and yesterday's digest doesn't exist yet.
``ASSISTANT_PLAN_EXECUTOR`` picks where it runs, as for plans: ``temporal``
(``DailyInsightWorkflow``, id ``insight:{org}:{date}``) or ``inline``.
"""

import logging
from datetime import date, datetime

from django.utils import timezone

from apps.assistant.insights import delivery, feedback, pipeline
from apps.assistant.plans.starter import ASSISTANT_QUEUE, _mode
from apps.assistant.repositories.insights import (
    daily_insight_repository,
    insight_config_repository,
)
from apps.common.db import release_db_connection

logger = logging.getLogger(__name__)

WORKFLOW = "DailyInsightWorkflow"


def workflow_id(organisation_id, day: date) -> str:
    return f"insight:{organisation_id}:{day.isoformat()}"


async def dispatch_due(now: datetime | None = None) -> int:
    """Start the digests that are due. Returns how many were started."""

    now = now or timezone.now()
    started = 0
    for config in await insight_config_repository.enabled():
        organisation = config.organisation
        if not pipeline.is_due(config, organisation, now):
            continue

        day = pipeline.covered_day(config, organisation, now)
        existing = await daily_insight_repository.one(
            organisation_id=config.organisation_id, day=day
        )
        if existing is not None:
            continue

        try:
            await feedback.adjust(config)
            await start(config.organisation_id, day)
            started += 1
        except Exception:
            logger.warning("Insight dispatch failed", exc_info=True)

    return started


async def start(organisation_id, day: date, *, force: bool = False) -> str:
    mode = _mode()
    if mode == "inline":
        await build_and_deliver(organisation_id, day, force=force)
        return "inline"

    if mode != "temporal":
        return "skipped"

    return await _start_workflow(str(organisation_id), day, force)


async def build_and_deliver(organisation_id, day: date, *, force=False) -> dict:
    digest = await pipeline.build_digest(organisation_id, day, force=force)
    if digest is None:
        digest = await daily_insight_repository.one(
            organisation_id=organisation_id, day=day
        )

    sent = await delivery.deliver(digest) if digest else 0
    return {"status": digest.status if digest else "missing", "sent": sent}


async def _start_workflow(organisation_id: str, day: date, force: bool) -> str:
    from temporalio.common import WorkflowIDConflictPolicy
    from temporalio.exceptions import WorkflowAlreadyStartedError

    from apps.common.temporal import connect_temporal

    await release_db_connection()
    client = await connect_temporal()

    try:
        await client.start_workflow(
            WORKFLOW,
            args=[organisation_id, day.isoformat(), force],
            id=workflow_id(organisation_id, day),
            task_queue=ASSISTANT_QUEUE,
            id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
        )
    except WorkflowAlreadyStartedError:
        return "exists"

    return "started"

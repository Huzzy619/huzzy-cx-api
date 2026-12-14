"""Ask Kora plan activities. Each calls Django, which runs the step as the
plan's creator and keeps it idempotent (ASK-PLAN-20, 21)."""

from temporalio import activity

from temporal_worker.common.activity_http import activity_post


def _body(payload: dict, **extra) -> dict:
    return {
        "plan_id": payload["plan_id"],
        "organisation_id": payload["organisation_id"],
        **extra,
    }


@activity.defn
async def plan_outline(payload: dict) -> dict:
    return await activity_post("/internal/assistant/plans/outline", _body(payload))


@activity.defn
async def plan_run_step(payload: dict) -> dict:
    return await activity_post(
        "/internal/assistant/plans/run-step",
        _body(payload, index=payload["index"]),
        timeout=60.0,
    )


@activity.defn
async def plan_finish(payload: dict) -> dict:
    return await activity_post("/internal/assistant/plans/finish", _body(payload))


@activity.defn
async def insight_build(payload: dict) -> dict:
    return await activity_post(
        "/internal/assistant/insights/build", payload, timeout=600.0
    )


@activity.defn
async def insight_deliver(payload: dict) -> dict:
    return await activity_post(
        "/internal/assistant/insights/deliver", payload, timeout=300.0
    )

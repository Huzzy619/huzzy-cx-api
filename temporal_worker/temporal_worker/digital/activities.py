"""Text agent activities: each one asks the API to do one thing."""

from temporalio import activity

from temporal_worker.common.activity_http import activity_post


@activity.defn
async def run_text_turn(payload: dict) -> dict:
    """Answer the customer. Longer than the API's own limit for a turn."""

    return await activity_post("/internal/messaging/turn", payload, timeout=125.0)


@activity.defn
async def give_up_turn(payload: dict) -> dict:
    """The agent could not answer: apologise and pass the customer to people."""

    return await activity_post("/internal/messaging/turn-failed", payload)


@activity.defn
async def offer_to_people(payload: dict) -> dict:
    return await activity_post("/internal/messaging/offer", payload)


@activity.defn
async def close_conversation(payload: dict) -> dict:
    return await activity_post("/internal/messaging/close", payload)

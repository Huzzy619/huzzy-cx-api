"""Plane liveness activities shared across idle task queues."""

from temporalio import activity


@activity.defn
async def queue_ready() -> str:
    return "ready"

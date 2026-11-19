"""Activities call Django. This process does not import Django or retry HTTP."""

from temporalio import activity

from temporal_worker.common.activity_http import activity_post


@activity.defn
async def execute_dag_node(payload: dict) -> dict:
    return await activity_post("/internal/workflows/node", payload)

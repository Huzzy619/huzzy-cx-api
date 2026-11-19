"""Activities call Django. This process does not import Django or retry HTTP."""

from temporalio import activity

from temporal_worker.common.activity_http import activity_post


@activity.defn
async def dispatch_notification(payload: dict) -> dict:
    return await activity_post(
        "/internal/notifications/dispatch",
        {
            "inbox_item_id": payload["inbox_item_id"],
            "organisation_id": payload["organisation_id"],
            "correlation_id": payload.get("correlation_id") or "",
        },
    )

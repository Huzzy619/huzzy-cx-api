"""Start notification delivery from the outbox consumer.

Celery is the default. Temporal is used only when TEMPORAL_JOBS_NOTIFY is
temporal, and the client is not constructed otherwise.
"""

import logging
from datetime import timedelta

from asgiref.sync import sync_to_async
from django.conf import settings

from apps.common.db import release_db_connection

logger = logging.getLogger(__name__)

JOBS_QUEUE = "kora.jobs"
ACTIVITY = "dispatch_notification"


def notify_activity_id(inbox_item_id) -> str:
    return f"notify:{inbox_item_id}"


async def start_notification_dispatch(*, inbox_item_id, organisation_id) -> str:
    mode = str(getattr(settings, "TEMPORAL_JOBS_NOTIFY", "celery") or "celery")
    if mode == "temporal":
        return await _start(
            inbox_item_id=str(inbox_item_id),
            organisation_id=str(organisation_id),
        )
    from workers.notification_tasks import dispatch_notification

    await sync_to_async(dispatch_notification.delay)(
        str(inbox_item_id), str(organisation_id)
    )
    return "celery"


async def _start(*, inbox_item_id: str, organisation_id: str) -> str:
    from temporalio.client import Client
    from temporalio.common import ActivityIDConflictPolicy, ActivityIDReusePolicy
    from temporalio.exceptions import ActivityAlreadyStartedError

    activity_id = notify_activity_id(inbox_item_id)
    await release_db_connection()
    client = await Client.connect(
        settings.TEMPORAL_ADDRESS,
        namespace=settings.TEMPORAL_NAMESPACE,
    )
    try:
        await client.start_activity(
            ACTIVITY,
            args=[
                {
                    "inbox_item_id": inbox_item_id,
                    "organisation_id": organisation_id,
                }
            ],
            id=activity_id,
            task_queue=JOBS_QUEUE,
            start_to_close_timeout=timedelta(seconds=30),
            id_conflict_policy=ActivityIDConflictPolicy.USE_EXISTING,
            id_reuse_policy=ActivityIDReusePolicy.REJECT_DUPLICATE,
        )
    except ActivityAlreadyStartedError:
        logger.info("notification activity exists id=%s", activity_id)
        return "exists"
    except Exception as exc:
        if "already" in str(exc).lower():
            logger.info("notification activity exists id=%s", activity_id)
            return "exists"
        raise
    return "started"
    return "started"
    return "started"

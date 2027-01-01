"""Every queue in the organisation, and one queue's full set-up.

The centres pages list queues per contact centre; Ask Kora asks across them.
"""

from typing import Any
from uuid import UUID

from apps.common.base_service import BaseService
from apps.common.exceptions import NotFoundError
from apps.contact_centres.models import Queue
from apps.contact_centres.repositories import queue_repository


class ListOrganisationQueuesService(BaseService):
    def __init__(self, organisation_id, name: str | None = None):
        self.organisation_id = organisation_id
        self.name = (name or "").strip().lower()

    async def process(self, *args: Any, **kwargs: Any) -> list[Queue]:
        queues = await queue_repository.for_organisation(self.organisation_id)

        if self.name:
            queues = [queue for queue in queues if self.name in queue.name.lower()]

        return queues


class GetQueueConfigService(BaseService):
    def __init__(self, organisation_id, queue_id: UUID):
        self.organisation_id = organisation_id
        self.queue_id = queue_id

    async def process(self, *args: Any, **kwargs: Any) -> Queue:
        queue = await queue_repository.with_requirements(
            organisation_id=self.organisation_id, queue_id=self.queue_id
        )
        if queue is None:
            raise NotFoundError("Queue not found.")

        return queue


# The queue settings Ask Kora may change (``update_queue_setting``), each with
# how to read a value given as text.
QUEUE_SETTINGS = {
    "routing_strategy": Queue.RoutingStrategy.values,
    "overflow_action": Queue.OverflowAction.values,
    "max_wait_seconds": None,  # whole seconds, 5 to 3600
    "is_active": ["true", "false"],
}
MAX_WAIT_RANGE = (5, 3600)


def queue_setting_value(setting: str, value: str):
    """The value as the queue stores it. Raises ValueError with a plain reason."""

    allowed = QUEUE_SETTINGS.get(setting, [])

    if setting not in QUEUE_SETTINGS:
        raise ValueError(f"Kora can't change a queue's {setting}.")

    text = str(value).strip().lower()

    if setting == "max_wait_seconds":
        if not text.isdigit():
            raise ValueError("Maximum wait must be a whole number of seconds.")

        seconds = int(text)
        low, high = MAX_WAIT_RANGE
        if not low <= seconds <= high:
            raise ValueError(f"Maximum wait must be {low} to {high} seconds.")

        return seconds

    if text not in (allowed or []):
        raise ValueError(f"{setting} must be one of: {', '.join(allowed or [])}.")

    return text == "true" if setting == "is_active" else text


class UpdateQueueSettingService(BaseService):
    """Change one setting of a queue. Returns the value before and after."""

    def __init__(self, organisation_id, queue_id: UUID, *, setting: str, value: str):
        self.organisation_id = organisation_id
        self.queue_id = queue_id
        self.setting = setting
        self.value = value

    async def process(self, *args: Any, **kwargs: Any) -> dict:
        queue = await Queue.objects.filter(
            organisation_id=self.organisation_id, pk=self.queue_id
        ).afirst()
        if queue is None:
            raise NotFoundError("Queue not found.")

        new = queue_setting_value(self.setting, self.value)
        before = getattr(queue, self.setting)
        setattr(queue, self.setting, new)
        await queue.asave(update_fields=[self.setting, "updated_at"])

        return {"queue": queue.name, "before": before, "after": new}

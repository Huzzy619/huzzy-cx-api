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

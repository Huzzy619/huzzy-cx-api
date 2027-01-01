"""Which queues an agent takes work from (``AgentQueueMembership``).

Used by Ask Kora's ``assign_agent_to_queue`` and ``remove_agent_from_queue``.
Both are safe to run twice: adding an existing member or removing a missing
one changes nothing.
"""

from typing import Any

from apps.agents.models import AgentQueueMembership
from apps.common.base_service import BaseService
from apps.common.exceptions import NotFoundError
from apps.common.tenancy import assert_same_organisation
from apps.contact_centres.models import Queue
from apps.workforce.models import AgentProfile


async def queue_names(agent_id) -> list[str]:
    names = AgentQueueMembership.objects.filter(agent_id=agent_id).values_list(
        "queue__name", flat=True
    )
    return sorted([name async for name in names])


async def _agent_and_queue(organisation_id, agent_id, queue_id):
    agent = await (
        AgentProfile.objects.select_related("organisation", "membership__user")
        .filter(organisation_id=organisation_id, pk=agent_id)
        .afirst()
    )

    queue = await Queue.objects.filter(
        organisation_id=organisation_id, pk=queue_id
    ).afirst()
    if agent is None or queue is None:
        raise NotFoundError("Agent or queue not found.")

    assert_same_organisation(
        organisation=agent.organisation, objects=[("queue", queue)]
    )
    return agent, queue


class AddAgentToQueueService(BaseService):
    def __init__(self, *, organisation_id, agent_id, queue_id):
        self.organisation_id = organisation_id
        self.agent_id = agent_id
        self.queue_id = queue_id

    async def process(self, *args: Any, **kwargs: Any) -> dict:
        """{"added": True} when the agent wasn't in the queue before."""

        agent, queue = await _agent_and_queue(
            self.organisation_id, self.agent_id, self.queue_id
        )
        _row, added = await AgentQueueMembership.objects.aget_or_create(
            agent=agent,
            queue=queue,
            defaults={"organisation_id": self.organisation_id},
        )
        return {"added": added, "queue": queue.name}


class RemoveAgentFromQueueService(BaseService):
    def __init__(self, *, organisation_id, agent_id, queue_id):
        self.organisation_id = organisation_id
        self.agent_id = agent_id
        self.queue_id = queue_id

    async def process(self, *args: Any, **kwargs: Any) -> dict:
        """{"removed": True} when the agent was in the queue."""

        agent, queue = await _agent_and_queue(
            self.organisation_id, self.agent_id, self.queue_id
        )
        deleted, _ = await AgentQueueMembership.objects.filter(
            agent=agent, queue=queue
        ).adelete()
        return {"removed": deleted > 0, "queue": queue.name}

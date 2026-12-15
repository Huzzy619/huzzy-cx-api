"""Routing tools: queues, how each is set up, and the skills agents have.

Live queue figures (waiting, service level now) arrive with the live tools
in AK06.
"""

from uuid import UUID

from pydantic import BaseModel, Field

from apps.assistant.tools.registry import assistant_tool
from apps.assistant.tools.spec import NoArgs, ToolContext
from apps.common.permissions import Permission
from apps.contact_centres.services.centres import ListContactCentresService
from apps.contact_centres.services.queues import (
    GetQueueConfigService,
    ListOrganisationQueuesService,
)
from apps.workforce.services.roster import ListSkillsService

CENTRE_VIEWS = "apps.contact_centres.views.centres"


def queue_row(queue) -> dict:
    return {
        "id": str(queue.id),
        "name": queue.name,
        "contact_centre": queue.contact_centre.name if queue.contact_centre else None,
        "routing_strategy": queue.routing_strategy,
        "max_wait_seconds": queue.max_wait_seconds,
        "overflow_action": queue.overflow_action,
        "overflow_queue": queue.overflow_queue.name if queue.overflow_queue else None,
        "active": queue.is_active,
    }


@assistant_tool(
    name="list_queues",
    domain="routing",
    label="Looking up queues",
    description=(
        "Every queue in the organisation with its contact centre, routing "
        "strategy, longest wait before overflow, and where it overflows to."
    ),
    permission=Permission.ROUTING_READ,
    examples=(
        "What queues do we have?",
        "Which queues overflow to voicemail?",
        "How long can a caller wait in each queue?",
    ),
    mirrors=f"{CENTRE_VIEWS}.list_queues",
)
async def list_queues(ctx: ToolContext, args: NoArgs) -> dict:
    queues = await ListOrganisationQueuesService(ctx.organisation_id).process()
    return {"items": [queue_row(queue) for queue in queues]}


class QueueArgs(BaseModel):
    queue_id: UUID = Field(description="From list_queues or resolve_queue.")


@assistant_tool(
    name="queue_config",
    domain="routing",
    label="Checking the queue set-up",
    description=(
        "How one queue is set up: routing strategy, overflow, business hours "
        "and the skills (with minimum proficiency) an agent needs."
    ),
    permission=Permission.ROUTING_READ,
    args_model=QueueArgs,
    examples=(
        "What skills does the billing queue need?",
        "What are the business hours of the sales queue?",
        "Where does the support queue overflow to?",
    ),
    mirrors=f"{CENTRE_VIEWS}.list_queues",
)
async def queue_config(ctx: ToolContext, args: QueueArgs) -> dict:
    queue = await GetQueueConfigService(ctx.organisation_id, args.queue_id).process()
    return queue_row(queue) | {
        "business_hours": queue.business_hours or {},
        "required_skills": [
            {"skill": item.skill.name, "min_proficiency": item.min_proficiency}
            for item in queue.requirements.all()
        ],
    }


@assistant_tool(
    name="list_skills",
    domain="routing",
    label="Looking up skills",
    description="The skills agents can have, with how many agents have each.",
    permission=Permission.ROUTING_READ,
    args_model=NoArgs,
    examples=(
        "What skills do we route on?",
        "How many agents have the Spanish skill?",
    ),
)
async def list_skills(ctx: ToolContext, args: NoArgs) -> dict:
    skills = await ListSkillsService(ctx.organisation_id).process()
    return {
        "items": [
            {
                "name": skill.name,
                "description": skill.description,
                "agents": getattr(skill, "agents", None),
            }
            for skill in skills
        ]
    }


@assistant_tool(
    name="list_contact_centres",
    domain="routing",
    label="Looking up contact centres",
    description="The organisation's contact centres. A new AI agent belongs to one.",
    permission=Permission.ROUTING_READ,
    examples=(
        "Which contact centres do we have?",
        "Where should the new agent live?",
    ),
    mirrors=f"{CENTRE_VIEWS}.list_contact_centres",
)
async def list_contact_centres(ctx: ToolContext, args: NoArgs) -> dict:
    centres = await ListContactCentresService(ctx.organisation_id).process()
    return {
        "items": [
            {"id": str(centre.id), "name": centre.name, "active": centre.is_active}
            for centre in centres
        ]
    }

"""Write tools on routing (AK08): queue membership and queue settings.

"Move Ngozi to Billing until 3pm" is ``assign_agent_to_queue`` with
``until``: at 3pm the plan engine removes her again by itself (the step's
inverse). Every change here can be undone. The model's call only proposes a
plan step; the change runs after the user approves the plan.
"""

from datetime import datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, Field, field_validator

from apps.assistant.tools import effects
from apps.assistant.tools.registry import register_write_tool
from apps.assistant.tools.spec import (
    Preview,
    Redaction,
    StepBlocked,
    ToolContext,
    WriteContract,
)
from apps.common.exceptions import KoraError
from apps.common.permissions import Permission


class UntilArgs(BaseModel):
    """Arguments of a change that may last only until a time."""

    until: datetime | None = Field(
        default=None,
        title="Until",
        description=(
            "Optional end time, ISO with the UTC offset: the change goes back "
            "by itself then."
        ),
    )

    @field_validator("until")
    @classmethod
    def has_timezone(cls, value: datetime | None) -> datetime | None:
        if value is not None and value.tzinfo is None:
            raise ValueError("until needs a UTC offset, e.g. 15:00+01:00.")
        return value


async def _names(ctx: ToolContext, agent_id: UUID, queue_id: UUID) -> dict:
    from apps.agents.services.queue_membership import queue_names
    from apps.contact_centres.models import Queue
    from apps.workforce.models import AgentProfile

    agent = (
        await AgentProfile.objects.filter(
            organisation_id=ctx.organisation_id, pk=agent_id
        )
        .values("membership__user__full_name", "membership__user__email")
        .afirst()
    )

    queue = (
        await Queue.objects.filter(organisation_id=ctx.organisation_id, pk=queue_id)
        .values_list("name", flat=True)
        .afirst()
    )

    if agent is None:
        raise StepBlocked("That person isn't in your organisation.")
    if queue is None:
        raise StepBlocked("That queue isn't in your organisation.")

    name = agent["membership__user__full_name"] or agent["membership__user__email"]
    return {"agent": name, "queue": queue, "queues": await queue_names(agent_id)}


def _list(names: list[str]) -> str:
    return ", ".join(names) if names else "no queues"


def _until_words(ctx: ToolContext, until: datetime | None) -> str:
    return f" until {effects.local_time(ctx, until)}" if until else ""


# assign_agent_to_queue / remove_agent_from_queue --------------------------------------


class MembershipArgs(UntilArgs):
    agent_id: UUID = Field(description="The agent: an id from resolve_person.")
    queue_id: UUID = Field(description="The queue: an id from resolve_queue.")


async def assign_preview(ctx: ToolContext, args: MembershipArgs) -> Preview:
    effects.check_until(args.until)
    found = await _names(ctx, args.agent_id, args.queue_id)
    if found["queue"] in found["queues"]:
        raise StepBlocked(f"{found['agent']} is already in {found['queue']}.")

    after = sorted([*found["queues"], found["queue"]])
    return Preview(
        description=(
            f"Add {found['agent']} to {found['queue']}{_until_words(ctx, args.until)}"
        ),
        before=_list(found["queues"]),
        after=_list(after),
    )


async def membership_observe(ctx: ToolContext, args: MembershipArgs, key: str):
    return await effects.recorded(ctx, key)


async def assign_execute(ctx: ToolContext, args: MembershipArgs, key: str) -> dict:
    from apps.agents.services.queue_membership import AddAgentToQueueService

    try:
        result = await AddAgentToQueueService(
            organisation_id=ctx.organisation_id,
            agent_id=args.agent_id,
            queue_id=args.queue_id,
        ).process()
    except KoraError as error:
        raise StepBlocked(error.message) from None

    return await effects.record(ctx, key, "assign_agent_to_queue", result)


def assign_inverse(args: MembershipArgs, result: dict):
    if not result.get("added"):
        return None  # they were already in the queue: nothing to take back
    return {
        "tool": "remove_agent_from_queue",
        "args": {"agent_id": str(args.agent_id), "queue_id": str(args.queue_id)},
    }


async def remove_preview(ctx: ToolContext, args: MembershipArgs) -> Preview:
    effects.check_until(args.until)
    found = await _names(ctx, args.agent_id, args.queue_id)
    if found["queue"] not in found["queues"]:
        raise StepBlocked(f"{found['agent']} isn't in {found['queue']}.")

    after = [name for name in found["queues"] if name != found["queue"]]
    return Preview(
        description=(
            f"Take {found['agent']} out of {found['queue']}"
            f"{_until_words(ctx, args.until)}"
        ),
        before=_list(found["queues"]),
        after=_list(after),
    )


async def remove_execute(ctx: ToolContext, args: MembershipArgs, key: str) -> dict:
    from apps.agents.services.queue_membership import RemoveAgentFromQueueService

    try:
        result = await RemoveAgentFromQueueService(
            organisation_id=ctx.organisation_id,
            agent_id=args.agent_id,
            queue_id=args.queue_id,
        ).process()
    except KoraError as error:
        raise StepBlocked(error.message) from None

    return await effects.record(ctx, key, "remove_agent_from_queue", result)


def remove_inverse(args: MembershipArgs, result: dict):
    if not result.get("removed"):
        return None
    return {
        "tool": "assign_agent_to_queue",
        "args": {"agent_id": str(args.agent_id), "queue_id": str(args.queue_id)},
    }


register_write_tool(
    name="assign_agent_to_queue",
    domain="routing_write",
    label="Adding to a queue",
    description=(
        "Add an agent to a queue so they take its work, optionally until a "
        "time. To move someone, also remove them from their other queue. "
        "Proposes a plan step."
    ),
    # Staffing the floor: supervisors move people between queues, as they
    # set their status. Changing a queue itself needs routing:manage.
    permission=Permission.PRESENCE_OVERRIDE,
    also_requires=(Permission.WORKFORCE_READ,),
    redaction=Redaction.RECORDS,
    args_model=MembershipArgs,
    examples=(
        "Move Ngozi to Billing until 3pm",
        "Add Tunde to the sales queue",
    ),
    write=WriteContract(
        dry_run=assign_preview,
        execute=assign_execute,
        observe=membership_observe,
        editable_fields=("until",),
        inverse=assign_inverse,
    ),
)

register_write_tool(
    name="remove_agent_from_queue",
    domain="routing_write",
    label="Taking out of a queue",
    description=(
        "Take an agent out of a queue, optionally until a time. Proposes a plan step."
    ),
    # Staffing the floor: supervisors move people between queues, as they
    # set their status. Changing a queue itself needs routing:manage.
    permission=Permission.PRESENCE_OVERRIDE,
    also_requires=(Permission.WORKFORCE_READ,),
    redaction=Redaction.RECORDS,
    args_model=MembershipArgs,
    examples=(
        "Take Ada off the complaints queue for the afternoon",
        "Remove Tunde from Sales",
    ),
    write=WriteContract(
        dry_run=remove_preview,
        execute=remove_execute,
        observe=membership_observe,
        editable_fields=("until",),
        inverse=remove_inverse,
    ),
)


# update_queue_setting -----------------------------------------------------------------


class QueueSetting(StrEnum):
    ROUTING_STRATEGY = "routing_strategy"
    MAX_WAIT_SECONDS = "max_wait_seconds"
    OVERFLOW_ACTION = "overflow_action"
    IS_ACTIVE = "is_active"


SETTING_WORDS = {
    QueueSetting.ROUTING_STRATEGY: "routing",
    QueueSetting.MAX_WAIT_SECONDS: "maximum wait (seconds)",
    QueueSetting.OVERFLOW_ACTION: "overflow action",
    QueueSetting.IS_ACTIVE: "open",
}


class QueueSettingArgs(UntilArgs):
    queue_id: UUID = Field(description="The queue: an id from resolve_queue.")
    setting: QueueSetting = Field(description="Which setting to change.")
    value: str = Field(
        min_length=1,
        max_length=40,
        title="New value",
        description=(
            "routing_strategy: round_robin or longest_idle. max_wait_seconds: "
            "5 to 3600. overflow_action: callback, ticket or terminate. "
            "is_active: true or false."
        ),
    )


async def queue_setting_preview(ctx: ToolContext, args: QueueSettingArgs) -> Preview:
    from apps.contact_centres.models import Queue
    from apps.contact_centres.services.queues import queue_setting_value

    effects.check_until(args.until)
    queue = await Queue.objects.filter(
        organisation_id=ctx.organisation_id, pk=args.queue_id
    ).afirst()
    if queue is None:
        raise StepBlocked("That queue isn't in your organisation.")

    try:
        new = queue_setting_value(args.setting, args.value)
    except ValueError as error:
        raise StepBlocked(str(error)) from None

    before = getattr(queue, args.setting)
    if before == new:
        raise StepBlocked(f"{queue.name} is already set that way.")

    words = SETTING_WORDS[args.setting]
    return Preview(
        description=(f"Change {queue.name}'s {words}{_until_words(ctx, args.until)}"),
        before=str(before),
        after=str(new),
    )


async def queue_setting_observe(ctx: ToolContext, args: QueueSettingArgs, key: str):
    return await effects.recorded(ctx, key)


async def queue_setting_execute(
    ctx: ToolContext, args: QueueSettingArgs, key: str
) -> dict:
    from apps.contact_centres.services.queues import UpdateQueueSettingService

    try:
        result = await UpdateQueueSettingService(
            ctx.organisation_id,
            args.queue_id,
            setting=args.setting,
            value=args.value,
        ).process()
    except (KoraError, ValueError) as error:
        raise StepBlocked(getattr(error, "message", str(error))) from None

    return await effects.record(ctx, key, "update_queue_setting", result)


def queue_setting_inverse(args: QueueSettingArgs, result: dict):
    before = result.get("before")
    if before is None:
        return None

    return {
        "tool": "update_queue_setting",
        "args": {
            "queue_id": str(args.queue_id),
            "setting": str(args.setting),
            "value": str(before).lower(),
        },
    }


register_write_tool(
    name="update_queue_setting",
    domain="routing_write",
    label="Changing a queue setting",
    description=(
        "Change one setting of a queue: routing strategy, maximum wait, "
        "overflow action, or whether it's open; optionally until a time. "
        "Proposes a plan step."
    ),
    permission=Permission.ROUTING_MANAGE,
    args_model=QueueSettingArgs,
    examples=(
        "Set Billing's max wait to 120 seconds",
        "Switch the sales queue to longest idle routing",
        "Close the complaints queue until 5pm",
    ),
    write=WriteContract(
        dry_run=queue_setting_preview,
        execute=queue_setting_execute,
        observe=queue_setting_observe,
        editable_fields=("value", "until"),
        inverse=queue_setting_inverse,
    ),
)


# set_agent_presence -------------------------------------------------------------------


class PresenceChoice(StrEnum):
    AVAILABLE = "available"
    BUSY = "busy"
    AWAY = "away"
    OFFLINE = "offline"


class PresenceArgs(UntilArgs):
    agent_id: UUID = Field(description="The agent: an id from resolve_person.")
    status: PresenceChoice = Field(title="Status", description="The new status.")


async def presence_preview(ctx: ToolContext, args: PresenceArgs) -> Preview:
    from apps.agents.presence import get_presence
    from apps.workforce.models import AgentProfile

    effects.check_until(args.until)

    agent = (
        await AgentProfile.objects.filter(
            organisation_id=ctx.organisation_id, pk=args.agent_id
        )
        .values("membership__user__full_name", "membership__user__email")
        .afirst()
    )
    if agent is None:
        raise StepBlocked("That person isn't in your organisation.")

    name = agent["membership__user__full_name"] or agent["membership__user__email"]
    current = await get_presence(
        organisation_id=ctx.organisation_id, agent_id=args.agent_id
    )
    if current.value == args.status:
        raise StepBlocked(f"{name} is already {args.status}.")

    return Preview(
        description=f"Set {name} to {args.status}{_until_words(ctx, args.until)}",
        before=current.value,
        after=str(args.status),
    )


async def presence_observe(ctx: ToolContext, args: PresenceArgs, key: str):
    return await effects.recorded(ctx, key)


async def presence_execute(ctx: ToolContext, args: PresenceArgs, key: str) -> dict:
    from ninja.errors import HttpError

    from apps.agents.services.presence import OverridePresenceService

    try:
        result = await OverridePresenceService(
            organisation_id=ctx.organisation_id,
            agent_id=args.agent_id,
            status=str(args.status),
        ).process()
    except HttpError as error:
        raise StepBlocked(str(error)) from None

    return await effects.record(ctx, key, "set_agent_presence", result)


def presence_inverse(args: PresenceArgs, result: dict):
    before = result.get("before")
    if before not in {choice.value for choice in PresenceChoice}:
        return None  # e.g. after-call work: not a status to set by hand

    return {
        "tool": "set_agent_presence",
        "args": {"agent_id": str(args.agent_id), "status": before},
    }


register_write_tool(
    name="set_agent_presence",
    domain="routing_write",
    label="Changing someone's status",
    description=(
        "Set an agent's status (available, busy, away, offline), optionally "
        "until a time. Proposes a plan step."
    ),
    permission=Permission.PRESENCE_OVERRIDE,
    also_requires=(Permission.WORKFORCE_READ,),
    redaction=Redaction.RECORDS,
    args_model=PresenceArgs,
    examples=(
        "Set Ada to away until 2pm",
        "Make Tunde available",
    ),
    write=WriteContract(
        dry_run=presence_preview,
        execute=presence_execute,
        observe=presence_observe,
        editable_fields=("status", "until"),
        inverse=presence_inverse,
    ),
)

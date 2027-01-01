"""Write tools (AK07): changes Kora can make, only through an approved plan.

The model's call to one of these only adds a step to a plan (ASK-PLAN-01).
Each tool's ``WriteContract`` previews the change in plain words (dry run),
makes it once per idempotency key (execute), and says what happened for a key
(observe). All run as the user, after approval, in the plan engine.

Only LOW-risk tools exist in AK07: messaging teammates and reminders.
"""

from datetime import datetime, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from django.http import Http404
from django.utils import timezone
from pydantic import BaseModel, Field, field_validator

from apps.assistant.models import AssistantReminder
from apps.assistant.services.personal.inbox import send_to_inbox
from apps.assistant.tools.registry import register_write_tool
from apps.assistant.tools.spec import (
    Preview,
    Redaction,
    StepBlocked,
    ToolContext,
    WriteContract,
)
from apps.common.permissions import Permission

MESSAGE_EVENT = "assistant.teammate_message"
# Records one step may touch (ASK-PLAN-50).
MAX_RECIPIENTS = 50
REMIND_WITHIN = timedelta(days=30)


def _names(names: list[str]) -> str:
    if len(names) <= 2:
        return " and ".join(names)
    return f"{', '.join(names[:-1])} and {names[-1]}"


# notify_user ----------------------------------------------------------------------


class NotifyArgs(BaseModel):
    agent_ids: list[UUID] = Field(
        min_length=1,
        max_length=MAX_RECIPIENTS,
        description="Who to message: agent ids from resolve_person.",
    )
    message: str = Field(
        min_length=1,
        max_length=1000,
        title="Message",
        description="The message, as it will be sent.",
    )


async def _recipients(ctx: ToolContext, agent_ids: list[UUID]) -> list[tuple[str, str]]:
    """(user id, name) for each agent, all in the user's organisation."""

    from apps.workforce.services.workforce import GetAgentService

    found = []
    for agent_id in dict.fromkeys(agent_ids):
        try:
            agent = await GetAgentService(ctx.organisation_id, agent_id).process()
        except Http404:
            missing = "One of these people isn't in your organisation."
            raise StepBlocked(missing) from None

        user = agent.membership.user
        if user is None:
            raise StepBlocked("One of these people has no account to message.")

        found.append((str(user.id), user.full_name or user.email))

    return found


async def notify_preview(ctx: ToolContext, args: NotifyArgs) -> Preview:
    people = await _recipients(ctx, args.agent_ids)
    return Preview(
        description=f"Message {_names([name for _, name in people])}",
        after=args.message,
    )


def _sent_for(ctx: ToolContext, key: str):
    from apps.notifications.models import NotificationInboxItem

    return NotificationInboxItem.objects.filter(
        organisation_id=ctx.organisation_id, payload__idempotency_key=key
    )


async def notify_observe(ctx: ToolContext, args: NotifyArgs, key: str) -> dict | None:
    sent = [str(pk) async for pk in _sent_for(ctx, key).values_list("id", flat=True)]
    return {"inbox_ids": sent} if sent else None


async def notify_execute(ctx: ToolContext, args: NotifyArgs, key: str) -> dict:
    from apps.identity.models import User

    people = await _recipients(ctx, args.agent_ids)

    sender = (
        await User.objects.filter(pk=ctx.user_id)
        .values_list("full_name", flat=True)
        .afirst()
    )

    # Recipients an earlier attempt of this step already reached.
    reached = {
        str(user_id)
        async for user_id in _sent_for(ctx, key).values_list("user_id", flat=True)
    }
    for user_id, _name in people:
        if user_id in reached:
            continue
        await send_to_inbox(
            organisation_id=ctx.organisation_id,
            user_id=user_id,
            title=f"Message from {sender or 'a teammate'} (via Ask Kora)",
            body=args.message,
            payload={
                "event_type": MESSAGE_EVENT,
                "idempotency_key": key,
                "from_user_id": str(ctx.user_id),
            },
        )

    sent = await notify_observe(ctx, args, key) or {"inbox_ids": []}
    return {"sent_to": [name for _, name in people], **sent}


register_write_tool(
    name="notify_user",
    domain="actions",
    label="Messaging your teammates",
    description=(
        "Send teammates a message in Kora (their notifications and phone). "
        "Proposes a plan step; nothing is sent until the user approves the plan. "
        "Get agent ids with resolve_person first."
    ),
    permission=Permission.WORKFORCE_READ,
    redaction=Redaction.RECORDS,
    args_model=NotifyArgs,
    examples=(
        "Message Ngozi and Tunde that they're covering Billing until 3pm",
        "Tell Ada to call me back",
        "Let the team know the queue is busy",
    ),
    write=WriteContract(
        dry_run=notify_preview,
        execute=notify_execute,
        observe=notify_observe,
        editable_fields=("message",),
    ),
)


# create_reminder -------------------------------------------------------------------


class ReminderArgs(BaseModel):
    text: str = Field(
        min_length=1,
        max_length=300,
        title="Reminder",
        description="What to remind the user of.",
    )
    remind_at: datetime = Field(
        title="When",
        description="When, as an ISO date and time with the user's UTC offset.",
    )

    @field_validator("remind_at")
    @classmethod
    def has_timezone(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("remind_at needs a UTC offset, e.g. 15:00+01:00.")
        return value


def _when(ctx: ToolContext, at: datetime) -> str:
    local = at.astimezone(ZoneInfo(ctx.timezone or "UTC"))
    today = timezone.now().astimezone(local.tzinfo).date()
    day = (
        "today"
        if local.date() == today
        else "tomorrow"
        if local.date() == today + timedelta(days=1)
        else local.strftime("%a %d %b")
    )

    return f"{local:%H:%M} {day}"


async def reminder_preview(ctx: ToolContext, args: ReminderArgs) -> Preview:
    now = timezone.now()
    if args.remind_at <= now:
        raise StepBlocked("That time has passed. Pick a time in the future.")
    if args.remind_at > now + REMIND_WITHIN:
        raise StepBlocked("Reminders can be at most 30 days ahead.")

    return Preview(
        description=f"Remind you at {_when(ctx, args.remind_at)}",
        after=args.text,
    )


async def reminder_observe(
    ctx: ToolContext, args: ReminderArgs, key: str
) -> dict | None:
    reminder = await AssistantReminder.objects.filter(idempotency_key=key).afirst()
    if reminder is None:
        return None

    return {
        "reminder_id": str(reminder.id),
        "remind_at": reminder.remind_at.isoformat(),
    }


async def reminder_execute(ctx: ToolContext, args: ReminderArgs, key: str) -> dict:
    reminder, _created = await AssistantReminder.objects.aget_or_create(
        idempotency_key=key,
        defaults={
            "organisation_id": ctx.organisation_id,
            "user_id": ctx.user_id,
            "text": args.text,
            "remind_at": args.remind_at,
        },
    )
    return {
        "reminder_id": str(reminder.id),
        "remind_at": reminder.remind_at.isoformat(),
    }


register_write_tool(
    name="create_reminder",
    domain="actions",
    label="Setting a reminder",
    description=(
        "Remind the user of something at a time, in their Kora notifications "
        "and on their phone. Proposes a plan step; nothing is set until the "
        "user approves the plan."
    ),
    permission=None,
    args_model=ReminderArgs,
    examples=(
        "Remind me at 3pm to review the Billing queue",
        "Remind me tomorrow morning to check the campaign",
    ),
    write=WriteContract(
        dry_run=reminder_preview,
        execute=reminder_execute,
        observe=reminder_observe,
        editable_fields=("text", "remind_at"),
    ),
)

"""The user's inbox, approvals waiting, and the audit log (AK09).

``my_notifications`` is the user's own inbox, so every Ask Kora user has it.
``pending_approvals`` is for approvers; ``audit_search`` for roles that read
the audit log.
"""

from uuid import UUID

from pydantic import BaseModel, Field

from apps.actions.services.approvals import ListActionsService
from apps.actions.utils import Viewer
from apps.assistant.tools import periods
from apps.assistant.tools.periods import PeriodArgs
from apps.assistant.tools.registry import assistant_tool
from apps.assistant.tools.spec import NoArgs, Redaction, ToolContext
from apps.audit.repositories.audit import audit_event_repository
from apps.audit.services.events import actor_labels
from apps.common.permissions import Permission
from apps.notifications.services.inbox import ListInboxService

INBOX_SHOWN = 20


class InboxArgs(BaseModel):
    unread_only: bool = Field(True, description="Only notifications not yet read.")


@assistant_tool(
    name="my_notifications",
    domain="inbox",
    label="Checking your notifications",
    description="The user's own notifications, newest first.",
    permission=None,
    redaction=Redaction.RECORDS,
    args_model=InboxArgs,
    examples=(
        "Do I have any notifications?",
        "What did I miss?",
        "Any unread alerts for me?",
    ),
    mirrors="apps.notifications.views.inbox.list_notifications",
)
async def my_notifications(ctx: ToolContext, args: InboxArgs) -> dict:
    rows = await ListInboxService(
        organisation_id=ctx.organisation_id, user_id=ctx.user_id
    ).process()

    if args.unread_only:
        rows = rows.filter(read_at__isnull=True)

    return {
        "items": [
            {
                "id": str(row.id),
                "title": row.title,
                "body": row.body,
                "read": row.read_at is not None,
                "at": row.created_at,
            }
            async for row in rows[:INBOX_SHOWN]
        ]
    }


@assistant_tool(
    name="pending_approvals",
    domain="inbox",
    label="Checking approvals",
    description=(
        "Requests waiting for approval, which of them wait for the user, and "
        "what each would change."
    ),
    permission=Permission.APPROVALS_DECIDE,
    redaction=Redaction.RECORDS,
    examples=(
        "What's waiting for my approval?",
        "Are there any pending refunds?",
        "How many approvals are open?",
    ),
    mirrors="apps.actions.views.actions.list_actions",
)
async def pending_approvals(ctx: ToolContext, args: NoArgs) -> dict:
    approvals = await ListActionsService(
        organisation_id=ctx.organisation_id,
        status="pending",
        viewer=Viewer.of(ctx.principal),
    ).process()
    return {
        "items": [
            {
                "id": row["id"],
                "what": row["change"] or row["code"].replace("_", " "),
                "amount": row["amount"] if row["origin"] != "ask_kora" else None,
                "currency": row["currency"],
                "requested_by": row["initiator_name"],
                "via_ask_kora": row["origin"] == "ask_kora",
                "awaiting_me": row["awaiting_me"],
                "roles": row["required_roles"],
                "expires_at": row["expires_at"],
            }
            for row in await approvals.slice(0, 50)
        ]
    }


class AuditArgs(PeriodArgs):
    action: str = Field(
        "", max_length=80, description="Part of the action, e.g. 'publish'."
    )
    resource_type: str = Field(
        "", max_length=80, description="e.g. 'voice_agent', 'campaign', 'queue'."
    )
    actor_id: UUID | None = Field(
        None, description="Only this person's actions: an id from resolve_person."
    )


@assistant_tool(
    name="audit_search",
    domain="inbox",
    label="Searching the audit log",
    description=(
        "Who changed what and when, from the audit log, filtered by period, "
        "action, kind of record and person."
    ),
    permission=Permission.AUDIT_READ,
    redaction=Redaction.RECORDS,
    args_model=AuditArgs,
    examples=(
        "Who published the voice agent yesterday?",
        "What changes did Ada make this week?",
        "Show the audit log for campaigns this month",
    ),
    mirrors="apps.audit.views.events.list_audit_events",
)
async def audit_search(ctx: ToolContext, args: AuditArgs) -> dict:
    frm, to = periods.resolve(args, ctx.timezone)
    rows = await audit_event_repository.search(
        ctx.organisation_id,
        since=frm,
        until=to,
        action=args.action,
        resource_type=args.resource_type,
        actor_id=str(args.actor_id) if args.actor_id else "",
    )

    labels = await actor_labels({row.actor_id for row in rows})

    return periods.describe(frm, to) | {
        "items": [
            {
                "at": row.occurred_at,
                "who": labels.get(row.actor_id)
                or row.actor_type.replace("_", " ").capitalize(),
                "action": row.action,
                "record": row.resource_type,
                "record_id": row.resource_id,
            }
            for row in rows
        ]
    }

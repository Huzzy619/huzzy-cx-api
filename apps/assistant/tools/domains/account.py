"""Account reads (AK18): messaging channels, support cases and the security
audit trail. Each needs what its page route needs, and no more.

Channels are listed by name, kind and state only. Webhook addresses, tokens
and signing secrets stay on the Settings page.
"""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

from apps.assistant.tools.registry import assistant_tool
from apps.assistant.tools.spec import NoArgs, Redaction, ToolContext
from apps.audit.services.events import ListSecurityAuditEventsService
from apps.common.exceptions import NotFoundError
from apps.common.permissions import Permission
from apps.integrations.services import support_cases
from apps.messaging.services import connect

# Rows a tool returns; the page has the rest.
LIMIT = 25


@assistant_tool(
    name="messaging_channels",
    domain="account",
    label="Checking messaging channels",
    description=(
        "The WhatsApp, SMS and email channels the organisation has connected, "
        "with their state, the last error, if any, and who answers each one: "
        "a workflow, a named AI agent, or only the team."
    ),
    permission=Permission.ROUTING_READ,
    examples=(
        "Is WhatsApp connected?",
        "Which messaging channels do we have?",
        "Why is our SMS channel failing?",
        "Which agent answers our WhatsApp?",
    ),
    mirrors="apps.messaging.views.channels.list_channels",
)
async def messaging_channels(ctx: ToolContext, args: NoArgs) -> dict:
    channels = await connect.list_channels(
        organisation_id=UUID(str(ctx.organisation_id))
    )
    return {
        "items": [
            {
                "id": channel["id"],
                "name": channel["name"],
                "channel": channel["channel_type"],
                "provider": channel["provider_type"],
                "status": channel["status"],
                "address": channel["display_address"],
                "last_error": channel["last_error"],
                "has_workflow": bool(channel["workflow_definition_id"]),
                "answered_by": _answered_by(channel),
            }
            for channel in channels
        ]
    }


def _answered_by(channel: dict) -> str:
    if channel["workflow_definition_id"]:
        return "a workflow"
    return channel["answering_agent_name"] or "the team only, no published agent"


class CasesArgs(BaseModel):
    status: Literal["open", "pending", "resolved", "closed"] | None = Field(
        None, description="Only cases in this state."
    )
    customer_id: UUID | None = Field(
        None, description="Only this customer's cases. An id from find_customer."
    )


@assistant_tool(
    name="support_cases",
    domain="account",
    label="Looking up support cases",
    description=(
        "Support cases opened for customers, newest first: reference, subject, "
        "state and who it is for."
    ),
    permission=Permission.INTERACTIONS_READ,
    args_model=CasesArgs,
    redaction=Redaction.RECORDS,
    examples=(
        "Which support cases are open?",
        "Show this customer's cases",
        "How many cases are still pending?",
    ),
    mirrors="apps.integrations.views.support_cases.list_cases",
)
async def support_cases_tool(ctx: ToolContext, args: CasesArgs) -> dict:
    rows = support_cases.cases_for(
        organisation_id=ctx.organisation_id,
        status=args.status or "",
        customer_id=args.customer_id,
    )
    return {
        "items": [
            {
                "id": str(row.id),
                "reference": row.reference,
                "subject": row.subject,
                "status": row.status,
                "help_desk_status": row.external_status,
                "customer_id": str(row.customer_id) if row.customer_id else None,
                "opened_via": row.created_via,
                "opened_at": row.created_at,
                "updated_at": row.updated_at,
            }
            async for row in rows[:LIMIT]
        ]
    }


class CaseArgs(BaseModel):
    case_id: UUID = Field(description="An id from support_cases.")


@assistant_tool(
    name="support_case",
    domain="account",
    label="Opening the support case",
    description="One support case: reference, subject, state and who it is for.",
    permission=Permission.INTERACTIONS_READ,
    args_model=CaseArgs,
    redaction=Redaction.RECORDS,
    examples=("What is case CASE-1042 about?", "Open that support case"),
    mirrors="apps.integrations.views.support_cases.get_case",
)
async def support_case(ctx: ToolContext, args: CaseArgs) -> dict:
    try:
        row = await support_cases.get_case(
            organisation_id=ctx.organisation_id, case_id=args.case_id
        )
    except NotFoundError:
        raise NotFoundError("Support case not found.") from None

    return {
        "id": str(row.id),
        "reference": row.reference,
        "subject": row.subject,
        "status": row.status,
        "help_desk_status": row.external_status,
        "customer_id": str(row.customer_id) if row.customer_id else None,
        "opened_via": row.created_via,
        "opened_at": row.created_at,
        "updated_at": row.updated_at,
    }


class SecurityArgs(BaseModel):
    page: int = Field(1, ge=1, le=20, description="1 is the newest.")


@assistant_tool(
    name="security_audit",
    domain="account",
    label="Reading the security log",
    description=(
        "Sign-ins, role and permission changes, and other security events, "
        "newest first, with who did it and from which address."
    ),
    permission=Permission.AUDIT_READ,
    args_model=SecurityArgs,
    examples=(
        "Who changed permissions recently?",
        "Show the latest security events",
        "Any unusual sign-ins this week?",
    ),
    mirrors="apps.audit.views.events.list_security_audit_events",
)
async def security_audit(ctx: ToolContext, args: SecurityArgs) -> dict:
    page = await ListSecurityAuditEventsService(
        organisation_id=ctx.organisation_id, page=args.page, page_size=LIMIT
    ).process()
    return {
        "total": page["count"],
        "page": page["page"],
        "items": [
            {
                "at": row.created_at,
                "who": getattr(row, "_actor_label", "System"),
                "action": row.action,
                "record": row.resource_type,
                "from_address": row.ip_address,
            }
            for row in page["items"]
        ],
    }

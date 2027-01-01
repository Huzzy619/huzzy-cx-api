"""Customer tools: find a customer and read their history (ASK-CI-01).

The customer directory is open to everyone with ``interactions:read``, like
the Customers page. A customer's history follows the interactions rule:
agents see only the conversations they took.
"""

from uuid import UUID

from pydantic import BaseModel, Field

from apps.assistant.tools.domains.interactions import interaction_row
from apps.assistant.tools.registry import assistant_tool
from apps.assistant.tools.spec import Redaction, ToolContext
from apps.common.permissions import Permission
from apps.customers.services.customers import GetCustomerService, ListCustomersService
from apps.interactions.models import InteractionSummary
from apps.interactions.services.reading.access import ListInteractionsService

VIEWS = "apps.customers.views.customers"
MAX_CUSTOMERS = 10


class FindCustomerArgs(BaseModel):
    query: str = Field(
        "",
        max_length=120,
        description=(
            "Name, reference or full phone number. Leave out for all customers, "
            "newest first."
        ),
    )


@assistant_tool(
    name="find_customer",
    domain="customers",
    label="Looking up the customer",
    description=(
        "Find customers by name, reference or full phone number, or count them "
        "all. Returns how many there are and the first few, with ids for "
        "get_customer_history."
    ),
    permission=Permission.INTERACTIONS_READ,
    redaction=Redaction.RECORDS,
    args_model=FindCustomerArgs,
    examples=(
        "Find the customer Ada Obi",
        "Who is customer REF-1042?",
        "Look up the customer on +2348012345678",
        "How many customers do we have?",
    ),
    mirrors=f"{VIEWS}.list_customers",
)
async def find_customer(ctx: ToolContext, args: FindCustomerArgs) -> dict:
    found = await ListCustomersService(
        organisation_id=ctx.organisation_id, q=args.query
    ).process()
    items = [
        {
            "id": str(customer["id"]),
            "name": customer["display_name"] or None,
            "reference": customer["external_reference"] or None,
        }
        for customer in await found.slice(0, MAX_CUSTOMERS)
    ]
    return {"items": items, "showing": len(items), "total": await found.total()}


class CustomerHistoryArgs(BaseModel):
    customer_id: UUID = Field(description="From find_customer or the page.")
    limit: int = Field(10, ge=1, le=25)


async def _summaries(ids) -> dict:
    found: dict = {}
    async for interaction_id, text in (
        InteractionSummary.objects.filter(interaction_id__in=ids)
        .exclude(executive_summary="")
        .order_by("interaction_id", "-version")
        .values_list("interaction_id", "executive_summary")
    ):
        found.setdefault(interaction_id, text)

    return found


@assistant_tool(
    name="get_customer_history",
    domain="customers",
    label="Reading the customer's history",
    description=(
        "A customer's past conversations, newest first, each with its AI "
        "summary: what they contacted about and how it ended."
    ),
    permission=Permission.INTERACTIONS_READ,
    own_permission=Permission.INTERACTIONS_READ,
    redaction=Redaction.RECORDS,
    args_model=CustomerHistoryArgs,
    examples=(
        "Has this customer called before?",
        "What has Ada Obi contacted us about?",
        "Show this customer's history",
    ),
    mirrors=f"{VIEWS}.get_customer",
)
async def get_customer_history(ctx: ToolContext, args: CustomerHistoryArgs) -> dict:
    customer = await GetCustomerService(
        organisation_id=ctx.organisation_id, customer_id=args.customer_id
    ).process()

    rows = await ListInteractionsService(
        ctx.organisation_id,
        None,
        args.customer_id,
        view="mine" if ctx.own else None,
        membership_id=ctx.membership_id,
    ).process()

    interactions = [row async for row in rows[: args.limit]]
    summaries = await _summaries([row.id for row in interactions])

    return {
        "customer": {
            "id": str(customer.id),
            "name": customer.display_name or None,
            "reference": customer.external_reference or None,
        },
        "items": [
            interaction_row(row) | {"summary": summaries.get(row.id)}
            for row in interactions
        ],
        "showing": len(interactions),
    }

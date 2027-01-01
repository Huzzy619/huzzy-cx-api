"""Request a credit top-up (AK09).

Always high-risk: finance (or the owner) approves it first, whatever the
organisation's settings, then the step starts the payment. Payment itself
happens on the checkout page the step links to; Kora never pays.
"""

from pydantic import BaseModel, Field

from apps.assistant.tools import effects
from apps.assistant.tools.registry import register_write_tool
from apps.assistant.tools.spec import (
    Preview,
    Risk,
    StepBlocked,
    ToolContext,
    WriteContract,
)
from apps.billing.services.wallet.credits import get_or_create_wallet
from apps.billing.services.wallet.topup import request_top_up as start_top_up
from apps.common.exceptions import KoraError
from apps.common.permissions import Permission
from apps.organisations.repositories.organisation import organisation_repository

APPROVERS = ("finance", "owner")


class TopUpArgs(BaseModel):
    credits: int = Field(
        ge=100,
        le=1_000_000,
        title="Credits",
        description="How many credits to buy.",
    )


async def top_up_preview(ctx: ToolContext, args: TopUpArgs) -> Preview:
    organisation = await organisation_repository.aget(id=ctx.organisation_id)
    wallet = await get_or_create_wallet(organisation=organisation)
    return Preview(
        description=f"Request a top-up of {args.credits:,} credits",
        before=f"{wallet.balance:,} credits",
        after=f"{wallet.balance + args.credits:,} credits, once paid",
    )


async def top_up_observe(ctx: ToolContext, args: TopUpArgs, key: str):
    return await effects.recorded(ctx, key)


async def top_up_execute(ctx: ToolContext, args: TopUpArgs, key: str) -> dict:
    organisation = await organisation_repository.aget(id=ctx.organisation_id)

    try:
        snapshot = await start_top_up(
            organisation=organisation,
            amount=args.credits,
            idempotency_key=f"ask-kora:{key}",
        )
    except KoraError as error:
        raise StepBlocked(
            getattr(error, "message", "") or "Couldn't start the top-up."
        ) from None

    result = {
        "credits": args.credits,
        "checkout_url": snapshot.get("checkout_url"),
        "paid": not snapshot.get("pending_lago_top_up", True),
        "message": snapshot.get("message", ""),
    }

    return await effects.record(ctx, key, "request_top_up", result)


register_write_tool(
    name="request_top_up",
    domain="billing_write",
    label="Requesting a top-up",
    description=(
        "Ask to buy more credits. Finance or the owner approves it first; then "
        "a checkout link is made for payment. Proposes a plan step."
    ),
    permission=Permission.BILLING_TOP_UP,
    args_model=TopUpArgs,
    examples=(
        "Top up 5,000 credits",
        "Buy more credits before the weekend",
    ),
    mirrors="apps.billing.views.credits.post_top_up",
    write=WriteContract(
        dry_run=top_up_preview,
        execute=top_up_execute,
        observe=top_up_observe,
        editable_fields=("credits",),
        risk=Risk.HIGH,
        approval_roles=APPROVERS,
    ),
)

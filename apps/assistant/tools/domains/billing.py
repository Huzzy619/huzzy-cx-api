"""Billing tools (AK09): credit balance, where credits went, when they run
out, and invoices.

Every billing tool needs ``billing:read``; the forecast also needs
``billing:manage`` (owner and finance), because it is a spending decision.
"""

from datetime import UTC, datetime, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from django.db.models import Sum
from django.utils import timezone
from pydantic import BaseModel, Field

from apps.assistant.services.runs import metering
from apps.assistant.tools import periods
from apps.assistant.tools.periods import PeriodArgs
from apps.assistant.tools.registry import assistant_tool
from apps.assistant.tools.spec import NoArgs, ToolContext
from apps.billing.models import CreditLedgerEntry
from apps.billing.services.invoices import billing_summary, list_invoices
from apps.billing.services.operations import GetSubscriptionService
from apps.billing.services.wallet.credits import ledger_entries_queryset
from apps.common.permissions import Permission
from apps.organisations.repositories.organisation import organisation_repository

VIEWS = "apps.billing.views.credits"
# Days of spending the forecast averages over.
FORECAST_DAYS = 14


def _local_date(iso: str | None, zone: str) -> str | None:
    """The date in the user's time zone, so "renews on" matches the page."""

    if not iso:
        return None

    moment = datetime.fromisoformat(iso)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)

    return moment.astimezone(ZoneInfo(zone)).date().isoformat()


async def _organisation(ctx: ToolContext):
    return await organisation_repository.aget(id=ctx.organisation_id)


def _reason_label(reason: str) -> str:
    try:
        return CreditLedgerEntry.Reason(reason).label
    except ValueError:
        return reason.replace("_", " ").capitalize()


@assistant_tool(
    name="wallet_balance",
    domain="billing",
    label="Checking the credit balance",
    description=(
        "The organisation's credit balance, whether it is low, and this "
        "month's conversations by channel."
    ),
    permission=Permission.BILLING_READ,
    examples=(
        "How many credits do we have?",
        "Is our balance low?",
        "What's our wallet balance?",
    ),
    mirrors=f"{VIEWS}.get_billing_summary",
)
async def wallet_balance(ctx: ToolContext, args: NoArgs) -> dict:
    return await billing_summary(organisation=await _organisation(ctx))


@assistant_tool(
    name="usage_breakdown",
    domain="billing",
    label="Adding up credit use",
    description=(
        "Credits used in a period, by what used them (voice minutes, test "
        "calls), and Ask Kora's credits for each day."
    ),
    permission=Permission.BILLING_READ,
    args_model=PeriodArgs,
    examples=(
        "What did we spend credits on this month?",
        "How many credits did Ask Kora use this week?",
        "Break down our credit usage for last month",
    ),
)
async def usage_breakdown(ctx: ToolContext, args: PeriodArgs) -> dict:
    frm, to = periods.resolve(args, ctx.timezone)
    rows = (
        CreditLedgerEntry.objects.filter(
            organisation_id=ctx.organisation_id,
            created_at__gte=frm,
            created_at__lt=to,
            delta__lt=0,
        )
        .values("reason")
        .annotate(spent=Sum("delta"))
        .order_by("spent")
    )

    by_reason = [
        {
            "reason": row["reason"],
            "label": _reason_label(row["reason"]),
            "credits": -(row["spent"] or 0),
        }
        async for row in rows
    ]

    days = max(1, min(62, (to.date() - frm.date()).days + 1))
    ask_kora = await metering.credits_by_day(
        ctx.organisation_id, days=days, zone=ctx.timezone
    )

    return periods.describe(frm, to) | {
        "items": by_reason,
        "wallet_credits": sum(item["credits"] for item in by_reason),
        "ask_kora_by_day": ask_kora["days"],
        "ask_kora_credits": ask_kora["total"],
    }


@assistant_tool(
    name="credit_forecast",
    domain="billing",
    label="Forecasting credits",
    description=(
        "When the credit balance will run out at the recent rate of spending, "
        "with the method used. Owners and finance only."
    ),
    permission=Permission.BILLING_READ,
    also_requires=(Permission.BILLING_MANAGE,),
    examples=(
        "When will we run out of credits?",
        "How long will our balance last?",
        "Do we need to top up soon?",
    ),
)
async def credit_forecast(ctx: ToolContext, args: NoArgs) -> dict:
    summary = await billing_summary(organisation=await _organisation(ctx))
    since = timezone.now() - timedelta(days=FORECAST_DAYS)
    totals = await CreditLedgerEntry.objects.filter(
        organisation_id=ctx.organisation_id, created_at__gte=since, delta__lt=0
    ).aaggregate(spent=Sum("delta"))
    spent = -(totals["spent"] or 0)
    per_day = spent / FORECAST_DAYS
    balance = summary["balance"]
    run_out = None
    days_left = None

    if per_day > 0:
        days_left = int(balance / per_day)
        run_out = (timezone.now() + timedelta(days=days_left)).date().isoformat()

    return {
        "balance": balance,
        "burn_per_day": round(per_day, 1),
        "days_left": days_left,
        "run_out_date": run_out,
        "method": (
            f"Average credits used per day over the last {FORECAST_DAYS} days "
            f"({spent:,} in all), assumed to continue. Top-ups and price "
            "changes aren't included."
        ),
    }


@assistant_tool(
    name="invoices",
    domain="billing",
    label="Looking up invoices",
    description="The organisation's recent invoices with amount and status.",
    permission=Permission.BILLING_READ,
    examples=(
        "Show our recent invoices",
        "Is last month's invoice paid?",
        "How much was our last invoice?",
    ),
    mirrors=f"{VIEWS}.get_invoices",
)
async def invoices(ctx: ToolContext, args: NoArgs) -> dict:
    return await list_invoices(organisation=await _organisation(ctx))


@assistant_tool(
    name="subscription_plan",
    domain="billing",
    label="Checking the plan",
    description=(
        "The organisation's plan: name, state, when the period ends, seats "
        "used and allowed, what it includes, and any change waiting."
    ),
    permission=Permission.BILLING_READ,
    examples=(
        "What plan are we on?",
        "When does our subscription renew?",
        "How many seats does our plan include?",
    ),
    mirrors="apps.billing.views.subscriptions.get_subscription",
)
async def subscription_plan(ctx: ToolContext, args: NoArgs) -> dict:
    plan = await GetSubscriptionService(organisation_id=ctx.organisation_id).process()
    return {
        "plan": plan["plan_name"],
        "tier": plan["tier"],
        "interval": plan["interval"],
        "status": plan["status"],
        "currency": plan["currency"],
        "period_ends_at": _local_date(plan["current_period_ends_at"], ctx.timezone),
        "seats_used": plan["seat_count"],
        "seats_allowed": plan["max_seats"],
        "features": plan["features"],
        "cancels_at_period_end": plan["cancel_at_period_end"],
        "pending_change": plan.get("pending_change"),
    }


class HistoryArgs(BaseModel):
    direction: Literal["credit", "debit"] | None = Field(
        None, description="credit is money in (top-ups), debit is credits used."
    )


@assistant_tool(
    name="credit_history",
    domain="billing",
    label="Reading the credit ledger",
    description=(
        "The latest credit movements: top-ups, charges and refunds, each with "
        "the amount, why, and the balance after."
    ),
    permission=Permission.BILLING_READ,
    args_model=HistoryArgs,
    examples=(
        "Show our recent top-ups",
        "What were the last charges on our balance?",
        "When did we last add credits?",
    ),
    mirrors="apps.billing.views.credits.list_credit_ledger",
)
async def credit_history(ctx: ToolContext, args: HistoryArgs) -> dict:
    rows = ledger_entries_queryset(
        organisation=await _organisation(ctx), direction=args.direction
    )
    return {
        "items": [
            {
                "at": row.created_at,
                "credits": row.delta,
                "reason": _reason_label(row.reason),
                "balance_after": row.balance_after,
            }
            async for row in rows[:25]
        ]
    }

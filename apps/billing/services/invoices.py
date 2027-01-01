"""Invoices and month-to-date usage for the phone (M11).

Invoices live in Lago; Kora keeps no copy. When Lago isn't set up or the
workspace isn't linked yet, the phone shows "No invoices yet".
"""

from __future__ import annotations

import logging
from datetime import datetime

from django.conf import settings
from django.db.models import Count
from django.utils import timezone

from apps.billing.lago_client import get_lago_client, lago_configured
from apps.billing.models import BillingCustomerLink
from apps.billing.services.wallet.credits import get_or_create_wallet
from apps.common.exceptions import KoraError
from apps.interactions.models import Interaction
from apps.organisations.models import Organisation

logger = logging.getLogger(__name__)
INVOICES_SHOWN = 12


def month_start(now: datetime | None = None) -> datetime:
    now = timezone.localtime(now or timezone.now())
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


async def billing_summary(*, organisation: Organisation) -> dict:
    wallet = await get_or_create_wallet(organisation=organisation)
    start = month_start()
    usage = [
        {"channel": row["channel"], "conversations": row["n"]}
        async for row in Interaction.objects.filter(
            organisation_id=organisation.id, created_at__gte=start, is_simulation=False
        )
        .values("channel")
        .annotate(n=Count("id"))
        .order_by("-n")
    ]

    threshold = settings.BILLING_LOW_BALANCE_THRESHOLD

    return {
        "balance": wallet.balance,
        "low_balance": wallet.balance < threshold,
        "low_balance_threshold": threshold,
        "period_start": start.isoformat(),
        "usage": usage,
    }


async def list_invoices(*, organisation: Organisation) -> dict:
    link = await BillingCustomerLink.objects.filter(
        organisation_id=organisation.id
    ).afirst()
    if not lago_configured() or link is None:
        return {"available": False, "items": []}

    try:
        async with get_lago_client() as client:
            body = await client.list_invoices(
                external_customer_id=link.external_customer_id,
                per_page=INVOICES_SHOWN,
            )
    except KoraError:
        logger.warning("Lago invoices unavailable", exc_info=True)
        return {"available": False, "items": []}

    return {
        "available": True,
        "items": [_invoice(row) for row in body.get("invoices", [])],
    }


def _invoice(row: dict) -> dict:
    return {
        "id": str(row.get("lago_id", "")),
        "number": str(row.get("number", "")),
        "issued_on": row.get("issuing_date"),
        "amount_cents": int(row.get("total_amount_cents") or 0),
        "currency": str(row.get("currency") or "NGN"),
        "payment_status": str(row.get("payment_status") or "pending"),
        "file_url": str(row.get("file_url") or ""),
    }

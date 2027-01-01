"""Billing receipts, invoices and wallet alerts."""

from apps.notifications.messaging.context import frontend_url
from apps.notifications.messaging.listeners.actions.common import (
    first_name,
    format_date,
    format_money,
    format_number,
    payload_of,
)
from apps.notifications.messaging.notifications.manager import send_notification
from apps.notifications.messaging.notifications.schema import EmailConfig

BILLING_PATH = "app/settings/billing"


async def billing_recipients(organisation) -> list[tuple[object | None, str, str]]:
    """``(user_id, email, first_name)`` for everyone who gets billing email."""

    from apps.identity.models import OrganisationMembership

    if organisation.billing_email:
        return [(None, organisation.billing_email, "there")]

    return await _members(
        organisation,
        roles=[
            OrganisationMembership.Role.OWNER,
            OrganisationMembership.Role.FINANCE_APPROVER,
        ],
    )


async def _members(organisation, *, roles) -> list[tuple[object | None, str, str]]:
    from apps.identity.models import OrganisationMembership

    memberships = (
        OrganisationMembership.objects.select_related("user")
        .filter(
            organisation=organisation,
            status=OrganisationMembership.Status.ACTIVE,
            role__in=roles,
        )
        .order_by("created_at")
    )

    seen: set[str] = set()
    recipients = []
    async for membership in memberships:
        email = membership.user.email.lower()
        if email in seen:
            continue

        seen.add(email)
        user = membership.user
        recipients.append((user.id, user.email, first_name(user.full_name)))

    return recipients


def _amount(payload: dict) -> str:
    return format_money(payload.get("amount_cents"), payload.get("currency"))


async def _organisation(envelope: dict):
    from apps.organisations.models import Organisation

    return await Organisation.objects.filter(
        pk=envelope.get("organisation_id")
    ).afirst()


async def _send(
    envelope: dict,
    *,
    template: str,
    subject: str,
    data: dict,
    dedupe: str,
    recipients=billing_recipients,
) -> None:
    organisation = await _organisation(envelope)
    if organisation is None:
        return

    for user_id, email, name in await recipients(organisation):
        await send_notification(
            user_id=user_id,  # type: ignore[arg-type]
            contact=email,
            organisation_id=organisation.id,
            data={
                "first_name": name,
                "organisation_name": organisation.name,
                **data,
            },
            email_config=EmailConfig(template=template, subject=subject),
            dedupe_key=f"{dedupe}:{email.lower()}"[:200],
        )


async def send_payment_success(envelope: dict) -> None:
    payload = payload_of(envelope)
    amount = format_money(payload.get("amount_cents"), payload.get("currency"))
    purpose = payload.get("purpose") or ""
    await _send(
        envelope,
        template="billing/payment_success",
        subject=f"Payment received: {amount}",
        data={
            "amount": amount,
            "description": (
                "Credit top-up" if purpose == "wallet_top_up" else "Invoice payment"
            ),
            "reference": payload.get("reference") or "",
            "paid_at": format_date(payload.get("paid_at")),
            "payment_method": payload.get("payment_method") or "",
            "billing_url": frontend_url(BILLING_PATH),
        },
        dedupe=f"payment-success:{payload.get('reference')}",
    )


async def send_payment_failed(envelope: dict) -> None:
    payload = payload_of(envelope)
    amount = format_money(payload.get("amount_cents"), payload.get("currency"))
    await _send(
        envelope,
        template="billing/payment_failed",
        subject="Your Kora CX payment didn't go through",
        data={
            "amount": amount,
            "reference": payload.get("reference") or "",
            "reason": payload.get("reason") or "",
            "retry_url": payload.get("retry_url") or frontend_url(BILLING_PATH),
        },
        dedupe=f"payment-failed:{payload.get('reference')}",
    )


async def send_invoice_ready(envelope: dict) -> None:
    payload = payload_of(envelope)
    number = payload.get("invoice_number") or ""
    await _send(
        envelope,
        template="billing/invoice_ready",
        subject=f"Invoice {number} is ready".replace("  ", " "),
        data={
            "invoice_number": number,
            "amount": _amount(payload),
            "due_date": format_date(payload.get("due_date")),
            "pay_url": payload.get("pay_url") or frontend_url(BILLING_PATH),
        },
        dedupe=f"invoice-ready:{payload.get('invoice_id')}",
    )


async def send_credits_topped_up(envelope: dict) -> None:
    payload = payload_of(envelope)
    credits = format_number(payload.get("credits_added"))
    await _send(
        envelope,
        template="billing/credits_topped_up",
        subject=f"{credits} credits added to your Kora CX wallet",
        data={
            "credits_added": credits,
            "balance": format_number(payload.get("balance")),
            "reference": payload.get("reference") or "",
            "billing_url": frontend_url(BILLING_PATH),
        },
        dedupe=f"credits-topped-up:{payload.get('reference')}",
    )


async def send_low_balance(envelope: dict) -> None:
    payload = payload_of(envelope)
    await _send(
        envelope,
        template="billing/low_balance",
        subject="Your Kora CX credit balance is low",
        data={
            "balance": format_number(payload.get("balance")),
            "threshold": format_number(payload.get("threshold")),
            "top_up_url": frontend_url(BILLING_PATH),
        },
        dedupe=f"low-balance:{envelope.get('event_id')}",
    )


async def _owners_and_admins(organisation):
    from apps.identity.models import OrganisationMembership

    return await _members(
        organisation,
        roles=[
            OrganisationMembership.Role.OWNER,
            OrganisationMembership.Role.ADMIN,
        ],
    )


async def send_ai_messaging_allowance(envelope: dict) -> None:
    """At 100% the balance pays for replies; with no balance, people answer."""

    payload = payload_of(envelope)
    percent = int(payload.get("percent") or 0)
    used_up = percent >= 100
    await _send(
        envelope,
        template="billing/ai_messaging_allowance",
        subject=(
            "Your plan's AI messaging for this month is used up"
            if used_up
            else f"You've used {percent}% of this month's AI messaging"
        ),
        data={
            "percent": percent,
            "used_up": used_up,
            "used": format_number(payload.get("used")),
            "included": format_number(payload.get("included")),
            "billing_url": frontend_url(BILLING_PATH),
        },
        dedupe=f"ai-messaging:{envelope.get('event_id')}",
        recipients=_owners_and_admins,
    )


async def send_invoice_unpaid_reminder(envelope: dict) -> None:
    payload = payload_of(envelope)
    number = payload.get("invoice_number") or ""
    days = payload.get("days_open") or 0
    await _send(
        envelope,
        template="billing/invoice_unpaid_reminder",
        subject=f"Reminder: invoice {number} is unpaid".replace("  ", " "),
        data={
            "invoice_number": number,
            "amount": _amount(payload),
            "issued_on": format_date(payload.get("issued_on")),
            "days_open": days,
            "pay_url": payload.get("pay_url") or frontend_url(BILLING_PATH),
        },
        dedupe=f"invoice-unpaid:{payload.get('invoice_id')}:{days}",
    )

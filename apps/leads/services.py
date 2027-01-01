"""Save each lead, email sales and confirm to the visitor (S34 · ACT-52).

Owner decision: every lead is stored, and sales is emailed at ``SALES_LEADS_EMAIL``.
When that is unset the lead is still saved and the log says nobody was emailed;
success is never faked.
"""

import hashlib
import logging

from django.conf import settings
from django.utils import timezone

from apps.leads.models import Lead
from apps.notifications.messaging.listeners.actions.common import (
    first_name,
    format_when,
)
from apps.notifications.messaging.notifications.manager import send_notification
from apps.notifications.messaging.notifications.schema import EmailConfig

logger = logging.getLogger(__name__)

SOURCE_LABEL: dict[str, str] = {
    Lead.Source.CONTACT: "Contact request",
    Lead.Source.BOOK_DEMO: "Demo request",
}
SOURCE_NOUN: dict[str, str] = {
    Lead.Source.CONTACT: "message",
    Lead.Source.BOOK_DEMO: "demo request",
}


def ip_hash(ip: str | None) -> str:
    if not ip:
        return ""
    return hashlib.sha256(f"{settings.SECRET_KEY}:{ip}".encode()).hexdigest()


def sales_address() -> str:
    return (getattr(settings, "SALES_LEADS_EMAIL", "") or "").strip()


async def create_lead(*, data: dict, ip: str | None) -> Lead:
    """Save a sales enquiry, then email the sales team and the person.

    The lead is saved first and an email failing never loses it. The delivery
    status shows whether sales were told.
    """

    lead = await Lead.objects.acreate(
        **data,
        delivery_status=Lead.Delivery.NOT_CONFIGURED,
        ip_hash=ip_hash(ip),
    )

    context = {
        "name": lead.name,
        "email": lead.email,
        "company": lead.company,
        "role": lead.role,
        "phone": lead.phone,
        "team_size": lead.team_size,
        "message": lead.message,
        "source_label": SOURCE_LABEL[lead.source],
        "source_noun": SOURCE_NOUN[lead.source],
        "is_demo": lead.source == Lead.Source.BOOK_DEMO,
        "first_name": first_name(lead.name),
        "received_at": format_when(lead.created_at),
    }

    fields: list[str] = []
    to = sales_address()
    if not to:
        logger.warning(
            "lead saved but no sales email sent: SALES_LEADS_EMAIL is unset lead_id=%s",
            lead.id,
        )
    else:
        try:
            logs = await send_notification(
                user_id=None,
                contact=to,
                data=context,
                email_config=EmailConfig(
                    template="leads/sales_notification",
                    subject=f"{SOURCE_LABEL[lead.source]}: {lead.name}"
                    + (f" ({lead.company})" if lead.company else ""),
                    reply_to_email=lead.email,
                    reply_to_name=lead.name,
                ),
                bypass_preferences=True,
                dedupe_key=f"lead-sales:{lead.id}",
            )

            lead.sales_message_log_id = logs[0].id if logs else None
            lead.delivery_status = Lead.Delivery.QUEUED
        except Exception:  # noqa: BLE001 - the lead is saved; record the failure
            logger.exception("lead sales email failed lead_id=%s", lead.id)
            lead.delivery_status = Lead.Delivery.FAILED

        fields += ["sales_message_log_id", "delivery_status"]

    try:
        logs = await send_notification(
            user_id=None,
            contact=lead.email,
            data=context,
            email_config=EmailConfig(
                template="leads/confirmation",
                subject="We got your message — Kora CX",
            ),
            bypass_preferences=True,
            dedupe_key=f"lead-confirm:{lead.id}",
        )

        lead.confirmation_message_log_id = logs[0].id if logs else None
        fields.append("confirmation_message_log_id")
    except Exception:  # noqa: BLE001
        logger.exception("lead confirmation email failed lead_id=%s", lead.id)

    if fields:
        lead.updated_at = timezone.now()
        await lead.asave(update_fields=[*fields, "updated_at"])

    return lead

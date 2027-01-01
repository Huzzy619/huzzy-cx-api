"""Daily reminder sweeps. Each send is idempotent through MessageLog dedupe keys."""

import logging
import uuid
from datetime import timedelta

from asgiref.sync import async_to_sync
from django.conf import settings
from django.db.models import Exists, OuterRef
from django.utils import timezone

from apps.common.tasks import shared_task

logger = logging.getLogger(__name__)

UNPAID_REMINDER_DAYS = (7, 3)
MFA_NUDGE_INTERVAL = timedelta(days=7)


def _envelope(organisation_id, payload: dict) -> dict:
    return {
        "event_id": str(uuid.uuid4()),
        "organisation_id": str(organisation_id) if organisation_id else None,
        "occurred_at": timezone.now().isoformat(),
        "payload": payload,
    }


@shared_task(name="reminders.invitations")
def send_invitation_reminders() -> int:
    from apps.identity.models import OrganisationMembership
    from apps.notifications.messaging.listeners.actions import identity_actions

    now = timezone.now()
    ttl = timedelta(days=int(getattr(settings, "INVITATION_TTL_DAYS", 7)))
    pending = OrganisationMembership.objects.filter(
        status=OrganisationMembership.Status.INVITED,
        invitation_token__isnull=False,
        invited_at__lte=now - timedelta(hours=48),
        invited_at__gt=now - ttl,
    ).only("id", "organisation_id", "invited_at")

    sent = 0
    for membership in pending.iterator():
        invited_at = membership.invited_at
        if invited_at is None:
            continue

        age = now - invited_at
        stage = "expiring" if age >= ttl - timedelta(days=1) else "reminder"

        try:
            async_to_sync(identity_actions.send_invitation_reminder)(
                _envelope(
                    membership.organisation_id,
                    {"membership_id": str(membership.id), "stage": stage},
                )
            )
            sent += 1
        except Exception:  # noqa: BLE001
            logger.exception("invitation reminder failed membership=%s", membership.id)

    return sent


@shared_task(name="reminders.unpaid_invoices")
def send_unpaid_invoice_reminders() -> int:
    """Remind people about unpaid invoices at set ages.

    The stage is worked out from the invoice's age on every run, and the message's
    dedupe key stops the same stage being sent twice.
    """

    from apps.billing.models import BillingPaymentIntent
    from apps.notifications.messaging.listeners.actions import billing_actions

    now = timezone.now()
    open_intents = BillingPaymentIntent.objects.filter(
        purpose=BillingPaymentIntent.Purpose.INVOICE,
        status__in=[
            BillingPaymentIntent.Status.CREATED,
            BillingPaymentIntent.Status.PENDING,
        ],
        organisation__isnull=False,
        amount_cents__gt=0,
        created_at__lte=now - timedelta(days=min(UNPAID_REMINDER_DAYS)),
    )

    sent = 0
    for intent in open_intents.iterator():
        age_days = (now - intent.created_at).days
        stage = next((d for d in UNPAID_REMINDER_DAYS if age_days >= d), None)
        if stage is None:
            continue

        payload = intent.provider_payload
        payload = payload if isinstance(payload, dict) else {}

        try:
            async_to_sync(billing_actions.send_invoice_unpaid_reminder)(
                _envelope(
                    intent.organisation_id,
                    {
                        "invoice_id": intent.lago_invoice_id or str(intent.id),
                        "invoice_number": str(payload.get("invoice_number") or ""),
                        "amount_cents": intent.amount_cents,
                        "currency": intent.currency,
                        "issued_on": intent.created_at.isoformat(),
                        "days_open": stage,
                        "pay_url": intent.authorization_url or "",
                    },
                )
            )
            sent += 1
        except Exception:  # noqa: BLE001
            logger.exception("unpaid invoice reminder failed intent=%s", intent.id)

    return sent


@shared_task(name="reminders.mfa_setup")
def send_mfa_setup_nudges() -> int:
    """Weekly email to users with no MFA whose in-app snooze has passed."""

    from django.db.models import Q

    from apps.identity.models import MfaFactor, OrganisationMembership, User
    from apps.notifications.messaging.listeners.actions import reminder_actions
    from apps.notifications.models import MessageLog

    now = timezone.now()
    has_factor = MfaFactor.objects.filter(
        user=OuterRef("pk"), confirmed_at__isnull=False
    )
    has_membership = OrganisationMembership.objects.filter(
        user=OuterRef("pk"), status=OrganisationMembership.Status.ACTIVE
    )

    recently_nudged = MessageLog.objects.filter(
        user=OuterRef("pk"),
        template="reminders/mfa_setup_nudge",
        status__in=[MessageLog.Status.QUEUED, MessageLog.Status.SENT],
        created_at__gte=now - MFA_NUDGE_INTERVAL,
    )

    users = (
        User.objects.filter(is_active=True, created_at__lte=now - timedelta(days=1))
        .filter(
            Q(mfa_prompt_snoozed_until__isnull=True)
            | Q(mfa_prompt_snoozed_until__lte=now)
        )
        .annotate(
            _has_factor=Exists(has_factor),
            _has_membership=Exists(has_membership),
            _recent=Exists(recently_nudged),
        )
        .filter(_has_factor=False, _has_membership=True, _recent=False)
        .only("id")
    )

    week = now.strftime("%G-W%V")
    sent = 0
    for user in users.iterator():
        try:
            async_to_sync(reminder_actions.send_mfa_setup_nudge)(
                _envelope(None, {"user_id": str(user.id), "week": week})
            )
            sent += 1
        except Exception:  # noqa: BLE001
            logger.exception("mfa nudge failed user=%s", user.id)

    return sent

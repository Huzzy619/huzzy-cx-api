"""Lago-backed plan catalog and organisation subscription lifecycle."""

import hashlib
from datetime import UTC, datetime, timedelta
from typing import Any

from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.billing.lago_client import (
    LagoAPIError,
    LagoClient,
    LagoUnavailableError,
    lago_configured,
    lago_session,
)
from apps.billing.models import BillingCustomerLink, BillingPaymentIntent
from apps.billing.plan_catalog import (
    LEGACY_PLAN,
    PLAN_BY_CODE,
    PLAN_CATALOG,
    PlanSpec,
    plan_for_code,
)
from apps.billing.services.lago.provision import ensure_billing_link, get_billing_link
from apps.billing.services.paystack import checkout
from apps.billing.services.plans.seat_charges import active_seat_count
from apps.common.db import atomic_core
from apps.common.exceptions import (
    InvalidTransitionError,
    ServiceUnavailableError,
    ValidationError,
)
from apps.common.outbox import write_outbox_event
from apps.organisations.models import Organisation

_ENDED_STATUSES = frozenset({"terminated", "cancelled", "canceled"})


def _plan_object(response: dict) -> dict:
    return response.get("plan") or {}


def _subscription_object(response: dict) -> dict:
    return response.get("subscription") or {}


def _subscription_plan_code(subscription: dict) -> str:
    plan = subscription.get("plan") or {}
    return str(plan.get("code") or subscription.get("plan_code") or "")


def _isoformat(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _parse_provider_datetime(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value:
        parsed = parse_datetime(value)
    else:
        return None

    if parsed is None:
        return None

    return timezone.make_aware(parsed, UTC) if timezone.is_naive(parsed) else parsed


async def _get_subscription_if_present(*, client: LagoClient, external_id: str) -> dict:
    try:
        return _subscription_object(
            await client.get_subscription(external_id=external_id)
        )
    except LagoAPIError as exc:
        if exc.status_code != 404:
            raise
        return {}


def _public_plan(spec: PlanSpec, remote: dict) -> dict:
    currency = str(remote.get("amount_currency") or "").upper()
    if currency != "NGN":
        raise LagoUnavailableError(
            f"The {spec.name} plan is configured in an unsupported currency."
        )

    if str(remote.get("interval") or "").lower() != spec.interval:
        raise LagoUnavailableError(
            f"The {spec.name} plan has an unexpected billing interval."
        )

    # Seats are priced in Kora and prepaid with the plan interval on Paystack.
    # Free Forever Lago cannot override fixed-charge units per subscription.
    return {
        "code": spec.code,
        "tier": spec.tier,
        "name": spec.name,
        "interval": spec.interval,
        "interval_months": spec.interval_months,
        "currency": currency,
        "workspace_amount_cents": int(remote.get("amount_cents") or 0),
        "workspace_monthly_amount_cents": int(remote.get("amount_cents") or 0)
        // spec.interval_months,
        "seat_amount_cents": spec.seat_amount_cents,
        "seat_billed_monthly": False,
        "max_seats": spec.max_seats,
        "rank": spec.rank,
        "features": list(spec.features),
        "entitlements": dict(spec.entitlements),
    }


async def public_plan_catalog(*, client: LagoClient | None = None) -> list[dict]:
    if client is None and not lago_configured():
        raise ServiceUnavailableError("Billing plans are not configured.")

    if client is None:
        from apps.billing.cache import plan_catalog_cache

        return await plan_catalog_cache.aget_or_build(
            _plan_catalog_from_lago, plan_catalog_cache.catalog_version()
        )

    return await _plan_catalog_from_lago(client=client)


async def _plan_catalog_from_lago(*, client: LagoClient | None = None) -> list[dict]:
    """Our plans with the prices Lago will really charge.

    A plan missing in Lago is an error. Showing it would let someone choose a plan
    that cannot be billed.
    """

    async with lago_session(client, LagoClient) as lago:
        response = await lago.list_plans()
        remote_plans = {
            str(plan.get("code") or ""): plan for plan in response.get("plans") or []
        }
        missing = [spec.code for spec in PLAN_CATALOG if spec.code not in remote_plans]
        if missing:
            raise LagoUnavailableError(
                "The billing plan catalog is incomplete. Contact support.",
                missing_plan_codes=missing,
            )

        plans = []
        for spec in PLAN_CATALOG:
            response = await lago.get_plan(code=spec.code)
            remote = _plan_object(response) or remote_plans[spec.code]
            plans.append(_public_plan(spec, remote))

        return plans


# Back-compat alias for older call sites / tests.
_active_seat_count = active_seat_count


def _change_external_id(*, organisation_id, plan_code: str, key: str) -> str:
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:20]
    return f"org:{organisation_id}:plan:{plan_code}:{digest}"[:120]


@atomic_core
def _store_pending_change(
    *,
    organisation_id,
    plan_code: str,
    external_id: str,
    idempotency_key: str,
    effective_at: datetime,
) -> BillingCustomerLink:
    link = BillingCustomerLink.objects.select_for_update().get(
        organisation_id=organisation_id
    )
    if link.pending_subscription_external_id:
        if (
            link.pending_change_key != idempotency_key
            or link.pending_plan_code != plan_code
        ):
            raise InvalidTransitionError(
                "A plan change is already in progress.",
                pending_plan_code=link.pending_plan_code,
                pending_status=link.pending_change_status,
            )

        return link

    link.pending_subscription_external_id = external_id
    link.pending_plan_code = plan_code
    link.pending_change_key = idempotency_key
    link.pending_effective_at = effective_at
    link.pending_change_status = "processing"
    link.save(update_fields=[*link.PENDING_CHANGE_FIELDS, "updated_at"])

    return link


@atomic_core
def _set_pending_status(*, organisation_id, status: str) -> None:
    link = BillingCustomerLink.objects.select_for_update().get(
        organisation_id=organisation_id
    )
    link.pending_change_status = status
    link.save(update_fields=["pending_change_status", "updated_at"])


@atomic_core
def _promote_pending(
    *,
    organisation_id,
    external_id: str,
    plan_code: str,
    lago_subscription_id: str = "",
) -> BillingCustomerLink:
    link = BillingCustomerLink.objects.select_for_update().get(
        organisation_id=organisation_id
    )
    if (
        link.pending_subscription_external_id
        and link.pending_subscription_external_id != external_id
    ):
        return link

    link.external_subscription_id = external_id
    link.lago_subscription_id = lago_subscription_id or link.lago_subscription_id
    link.plan_code = plan_code
    link.subscription_status = "active"
    link.clear_pending_change()
    link.cancel_at_period_end = False
    link.save(
        update_fields=[
            "external_subscription_id",
            "lago_subscription_id",
            "plan_code",
            "subscription_status",
            *link.PENDING_CHANGE_FIELDS,
            "cancel_at_period_end",
            "updated_at",
        ]
    )

    write_outbox_event(
        organisation=link.organisation_id,
        aggregate_type="BillingCustomerLink",
        aggregate_id=link.id,
        event_type="billing.seats_changed",
        payload={"reason": "subscription_plan_changed"},
    )

    return link


@atomic_core
def _set_legacy_after_termination(
    *, organisation_id, external_id: str, clear_pending: bool
) -> BillingCustomerLink | None:
    link = (
        BillingCustomerLink.objects.select_for_update()
        .filter(
            organisation_id=organisation_id,
            external_subscription_id=external_id,
        )
        .first()
    )
    if link is None:
        return None

    link.plan_code = LEGACY_PLAN.code
    link.subscription_status = "terminated"
    link.cancel_at_period_end = False
    fields = ["plan_code", "subscription_status", "cancel_at_period_end"]

    if clear_pending:
        link.clear_pending_change()
        fields.extend(link.PENDING_CHANGE_FIELDS)

    link.save(update_fields=[*fields, "updated_at"])

    write_outbox_event(
        organisation=link.organisation_id,
        aggregate_type="BillingCustomerLink",
        aggregate_id=link.id,
        event_type="billing.seats_changed",
        payload={"reason": "subscription_terminated"},
    )

    return link


async def reconcile_subscription_terminated(*, external_id: str) -> bool:
    link = await BillingCustomerLink.objects.filter(
        external_subscription_id=external_id
    ).afirst()
    if link is None:
        return False

    if link.pending_subscription_external_id:
        # A paid change takes over from the terminated subscription.
        await reconcile_paid_subscription_for_external_id(
            external_id=link.pending_subscription_external_id
        )
        link = await BillingCustomerLink.objects.aget(pk=link.pk)
        if link.external_subscription_id != external_id:
            return True

        if link.pending_effective_at and link.pending_effective_at > timezone.now():
            # A change scheduled for later is kept.
            await _set_legacy_after_termination(
                organisation_id=link.organisation_id,
                external_id=external_id,
                clear_pending=False,
            )
            return True

        await _terminate_unpaid_change(link)

    await _set_legacy_after_termination(
        organisation_id=link.organisation_id,
        external_id=external_id,
        clear_pending=True,
    )

    return True


async def _terminate_unpaid_change(link: BillingCustomerLink) -> None:
    if not lago_configured():
        raise ServiceUnavailableError(
            "Billing is not configured for subscription reconciliation."
        )
    async with lago_session(None, LagoClient) as lago:
        pending = await _get_subscription_if_present(
            client=lago,
            external_id=link.pending_subscription_external_id,
        )
        if pending:
            await lago.terminate_subscription(
                external_id=link.pending_subscription_external_id,
                pending=str(pending.get("status") or "").lower() == "pending",
            )


async def reconcile_paid_subscription_invoice(
    *, organisation_id, lago_invoice_id: str
) -> bool:
    """Switch to the new plan once its invoice is paid.

    Returns ``False`` while anything is still missing: the payment, the start date
    or an active subscription in Lago. It is safe to call again. The old
    subscription ends before the new one is recorded as current, and one that is
    already gone is fine.
    """

    intent = await BillingPaymentIntent.objects.filter(
        organisation_id=organisation_id,
        lago_invoice_id=lago_invoice_id,
        purpose=BillingPaymentIntent.Purpose.INVOICE,
        status=BillingPaymentIntent.Status.SUCCEEDED,
    ).afirst()
    if intent is None or not _payment_confirmed(intent):
        return False

    external_ids = intent.subscription_external_ids
    if not isinstance(external_ids, list) or not external_ids:
        return False

    link = await BillingCustomerLink.objects.filter(
        organisation_id=organisation_id,
        pending_subscription_external_id__in=external_ids,
    ).afirst()
    if link is None or not link.pending_plan_code:
        return False

    if not lago_configured():
        raise ServiceUnavailableError(
            "Billing is not configured for subscription reconciliation."
        )

    if link.pending_effective_at and link.pending_effective_at > timezone.now():
        return False

    async with lago_session(None, LagoClient) as lago:
        subscription = await _get_subscription_if_present(
            client=lago,
            external_id=link.pending_subscription_external_id,
        )
        if str(subscription.get("status") or "").lower() != "active":
            return False

        if link.external_subscription_id != link.pending_subscription_external_id:
            try:
                await lago.terminate_subscription(
                    external_id=link.external_subscription_id
                )
            except LagoAPIError as exc:
                if exc.status_code != 404:
                    raise

        await _promote_pending(
            organisation_id=organisation_id,
            external_id=link.pending_subscription_external_id,
            plan_code=link.pending_plan_code,
            lago_subscription_id=str(subscription.get("lago_id") or ""),
        )

    return True


def _payment_confirmed(intent: BillingPaymentIntent) -> bool:
    payload = intent.provider_payload or {}
    return bool(
        payload.get("verify")
        or payload.get("lago_payment_status") == "succeeded"
        or (intent.amount_cents == 0 and payload.get("skipped"))
    )


async def reconcile_paid_subscription_for_external_id(*, external_id: str) -> bool:
    intents = BillingPaymentIntent.objects.filter(
        purpose=BillingPaymentIntent.Purpose.INVOICE,
        status=BillingPaymentIntent.Status.SUCCEEDED,
    ).order_by("-updated_at")
    async for intent in intents:
        if (
            external_id in intent.subscription_external_ids
            and intent.organisation_id is not None
        ):
            return await reconcile_paid_subscription_invoice(
                organisation_id=intent.organisation_id,
                lago_invoice_id=intent.lago_invoice_id,
            )

    return False


async def _load_or_create_subscription(
    *,
    client: LagoClient,
    link: BillingCustomerLink,
    spec: PlanSpec,
    external_id: str,
    effective_at: datetime,
) -> dict:
    existing = await _get_subscription_if_present(
        client=client, external_id=external_id
    )
    if existing:
        if _subscription_plan_code(existing) != spec.code:
            raise InvalidTransitionError(
                "The existing billing request has a different plan.",
                external_subscription_id=external_id,
            )

        return existing

    response = await client.create_subscription(
        external_customer_id=link.external_customer_id,
        plan_code=spec.code,
        external_id=external_id,
        billing_time="anniversary",
        subscription_at=_isoformat(effective_at),
        name=f"Kora {spec.name}",
    )

    return _subscription_object(response)


async def change_plan(
    *,
    organisation: Organisation,
    plan_code: str,
    idempotency_key: str,
    client: LagoClient | None = None,
) -> dict:
    """Move an organisation to another plan.

    One change runs at a time, and the same key continues the change it started.
    The pending change is saved before Lago is called, so a crash halfway can be
    picked up again. A change that starts now waits for payment. A later one is
    scheduled for the end of the period.
    """

    spec = PLAN_BY_CODE.get(plan_code)
    if spec is None:
        raise ValidationError("Select an available plan.")
    if not idempotency_key.strip():
        raise ValidationError("idempotency_key is required.")
    if not lago_configured() and client is None:
        raise ServiceUnavailableError("Billing is not configured.")

    link = await get_billing_link(organisation=organisation)
    if link is None or not link.lago_wallet_id:
        link = await ensure_billing_link(organisation=organisation)

    async with lago_session(client, LagoClient) as lago:
        if link.pending_subscription_external_id and (
            link.pending_change_key != idempotency_key
            or link.pending_plan_code != plan_code
        ):
            raise InvalidTransitionError("A plan change is already in progress.")

        current = await _get_subscription_if_present(
            client=lago, external_id=link.external_subscription_id
        )
        current_code = _subscription_plan_code(current) or link.plan_code
        if current_code == spec.code and not link.pending_subscription_external_id:
            return await subscription_snapshot(
                organisation=organisation, link=link, client=lago
            )

        if link.cancel_at_period_end:
            raise InvalidTransitionError(
                "Keep the current subscription before changing its plan."
            )

        if (
            link.pending_subscription_external_id
            and link.pending_change_status == "scheduled"
        ):
            return await subscription_snapshot(
                organisation=organisation, link=link, client=lago
            )

        effective_at = _change_effective_at(
            link=link,
            spec=spec,
            current_spec=plan_for_code(current_code),
            current=current,
            idempotency_key=idempotency_key,
        )

        external_id = link.pending_subscription_external_id or _change_external_id(
            organisation_id=organisation.id,
            plan_code=spec.code,
            key=idempotency_key,
        )

        link = await _store_pending_change(
            organisation_id=organisation.id,
            plan_code=spec.code,
            external_id=external_id,
            idempotency_key=idempotency_key,
            effective_at=effective_at,
        )

        await _load_or_create_subscription(
            client=lago,
            link=link,
            spec=spec,
            external_id=external_id,
            effective_at=effective_at,
        )

        if effective_at <= timezone.now() + timedelta(seconds=5):
            await _await_payment_for_change(organisation=organisation, client=lago)
        else:
            await _schedule_change(
                organisation=organisation,
                link=link,
                effective_at=effective_at,
                client=lago,
            )

        return await subscription_snapshot(organisation=organisation, client=lago)


def _change_effective_at(
    *,
    link: BillingCustomerLink,
    spec: PlanSpec,
    current_spec: PlanSpec,
    current: dict,
    idempotency_key: str,
) -> datetime:
    """Upgrades start now; downgrades wait for the renewal date."""

    if link.pending_effective_at and link.pending_change_key == idempotency_key:
        return link.pending_effective_at
    if current_spec.rank == 0 or spec.rank > current_spec.rank:
        return timezone.now()

    renewal = _parse_provider_datetime(current.get("current_billing_period_ending_at"))
    if renewal is None or renewal <= timezone.now():
        raise LagoUnavailableError(
            "The billing service did not return a future renewal date. "
            "The plan change cannot be scheduled safely."
        )

    return renewal


async def _await_payment_for_change(
    *, organisation: Organisation, client: LagoClient
) -> None:
    await _set_pending_status(
        organisation_id=organisation.id,
        status="awaiting_payment",
    )
    link = await BillingCustomerLink.objects.aget(organisation=organisation)
    # Don't wait for the Lago webhook — poll for the invoice and start
    # Paystack so the console can redirect in the same request.
    await checkout.ensure_subscription_checkout(
        organisation=organisation,
        link=link,
        client=client,
    )


async def _schedule_change(
    *,
    organisation: Organisation,
    link: BillingCustomerLink,
    effective_at: datetime,
    client: LagoClient,
) -> None:
    await client.update_subscription(
        external_id=link.external_subscription_id,
        ending_at=_isoformat(effective_at),
    )
    await _set_pending_status(
        organisation_id=organisation.id,
        status="scheduled",
    )


async def cancel_subscription(
    *, organisation: Organisation, client: LagoClient | None = None
) -> dict:
    if not lago_configured() and client is None:
        raise ServiceUnavailableError("Billing is not configured.")

    link = await get_billing_link(organisation=organisation)
    if link is None:
        raise ValidationError("This workspace does not have a billing subscription.")

    if link.pending_subscription_external_id:
        raise InvalidTransitionError(
            "Finish or retry the pending plan change before cancelling."
        )

    async with lago_session(client, LagoClient) as lago:
        subscription = _subscription_object(
            await lago.get_subscription(external_id=link.external_subscription_id)
        )
        effective_at = _parse_provider_datetime(
            subscription.get("current_billing_period_ending_at")
        )
        if effective_at is None:
            raise LagoUnavailableError(
                "The billing service did not return a renewal date. "
                "Cancellation was not scheduled."
            )

        await lago.update_subscription(
            external_id=link.external_subscription_id,
            ending_at=_isoformat(effective_at),
        )
        link.cancel_at_period_end = True
        await link.asave(update_fields=["cancel_at_period_end", "updated_at"])

        return await subscription_snapshot(organisation=organisation, client=lago)


async def keep_subscription(
    *, organisation: Organisation, client: LagoClient | None = None
) -> dict:
    if not lago_configured() and client is None:
        raise ServiceUnavailableError("Billing is not configured.")

    link = await get_billing_link(organisation=organisation)
    if link is None:
        raise ValidationError("This workspace does not have a billing subscription.")
    if not link.cancel_at_period_end:
        return await subscription_snapshot(organisation=organisation, link=link)

    async with lago_session(client, LagoClient) as lago:
        await lago.update_subscription(
            external_id=link.external_subscription_id,
            ending_at=None,
        )
        link.cancel_at_period_end = False
        await link.asave(update_fields=["cancel_at_period_end", "updated_at"])

        return await subscription_snapshot(organisation=organisation, client=lago)


async def subscription_snapshot(
    *,
    organisation: Organisation,
    link: BillingCustomerLink | None = None,
    client: LagoClient | None = None,
) -> dict:
    """The organisation's subscription as the console shows it.

    Not read-only: it first brings the link up to date with Lago, and starts the
    checkout for a change awaiting payment that has none yet.
    """

    link = link or await get_billing_link(organisation=organisation)
    if link is None:
        return _subscription_read(
            organisation=organisation,
            link=None,
            spec=LEGACY_PLAN,
            subscription={},
            seat_count=await _active_seat_count(organisation_id=organisation.id),
        )

    if client is None and not lago_configured():
        raise ServiceUnavailableError("Billing is not configured.")

    async with lago_session(client, LagoClient) as lago:
        link, subscription = await _sync_link_with_lago(link=link, client=lago)
        spec = plan_for_code(_subscription_plan_code(subscription) or link.plan_code)
        seat_count = await _active_seat_count(organisation_id=organisation.id)
        checkout_url, payment_reference = await _pending_checkout(
            organisation=organisation, link=link, client=lago
        )

        return _subscription_read(
            organisation=organisation,
            link=link,
            spec=spec,
            subscription=subscription,
            seat_count=seat_count,
            checkout_url=checkout_url,
            payment_reference=payment_reference,
        )


async def _sync_link_with_lago(
    *, link: BillingCustomerLink, client: LagoClient
) -> tuple[BillingCustomerLink, dict]:
    """Apply a termination or plan change Lago knows about and the link does not.

    Writes. Returns the up-to-date link and its Lago subscription.
    """

    subscription = _subscription_object(
        await client.get_subscription(external_id=link.external_subscription_id)
    )
    current_status = str(subscription.get("status") or "").lower()
    if current_status in _ENDED_STATUSES:
        old_external_id = link.external_subscription_id
        await reconcile_subscription_terminated(external_id=old_external_id)
        link = await BillingCustomerLink.objects.aget(pk=link.pk)
        if link.external_subscription_id != old_external_id:
            subscription = _subscription_object(
                await client.get_subscription(external_id=link.external_subscription_id)
            )
            current_status = str(subscription.get("status") or "").lower()

        if link.plan_code == LEGACY_PLAN.code:
            subscription = {}

    actual_code = _subscription_plan_code(subscription)
    if (
        actual_code in PLAN_BY_CODE
        and actual_code != link.plan_code
        and current_status not in _ENDED_STATUSES
    ):
        link.plan_code = actual_code
        await link.asave(update_fields=["plan_code", "updated_at"])

    return link, subscription


async def _pending_checkout(
    *, organisation: Organisation, link: BillingCustomerLink, client: LagoClient
) -> tuple[str | None, str | None]:
    """Checkout URL and payment reference for the plan change in progress.

    Starts the checkout (writes) when payment is awaited and none is open.
    """

    if not link.pending_subscription_external_id:
        return None, None

    intents = await checkout.open_subscription_intents(
        organisation_id=organisation.id,
        subscription_external_id=link.pending_subscription_external_id,
    )
    intent = intents[0] if intents else None
    has_url = intent is not None and bool(intent.authorization_url)
    if not has_url and link.pending_change_status == "awaiting_payment":
        started = await checkout.ensure_subscription_checkout(
            organisation=organisation,
            link=link,
            client=client,
        )
        intent = started or intent

    if intent is None:
        return None, None

    return intent.authorization_url or None, intent.reference


def _subscription_read(
    *,
    organisation: Organisation,
    link: BillingCustomerLink | None,
    spec: PlanSpec,
    subscription: dict,
    seat_count: int,
    checkout_url: str | None = None,
    payment_reference: str | None = None,
) -> dict:
    """The subscription for the billing page, from Lago's data and our own link."""

    period_end = _parse_provider_datetime(
        subscription.get("current_billing_period_ending_at")
    )
    return {
        "organisation_id": str(organisation.id),
        "plan_code": spec.code,
        "plan_name": spec.name,
        "tier": spec.tier,
        "interval": spec.interval,
        "status": (
            str(subscription.get("status") or link.subscription_status)
            if link
            else "not_subscribed"
        ),
        "currency": str(
            subscription.get("currency") or (link.currency if link else "NGN")
        ),
        "current_period_ends_at": period_end.isoformat() if period_end else None,
        "seat_count": seat_count,
        "max_seats": spec.max_seats,
        "entitlements": dict(spec.entitlements),
        "features": list(spec.features),
        "cancel_at_period_end": bool(link.cancel_at_period_end) if link else False,
        "pending_change": (
            {
                "plan_code": link.pending_plan_code,
                "plan_name": plan_for_code(link.pending_plan_code).name,
                "effective_at": (
                    link.pending_effective_at.isoformat()
                    if link.pending_effective_at
                    else None
                ),
                "status": link.pending_change_status,
            }
            if link and link.pending_plan_code
            else None
        ),
        "checkout_url": checkout_url,
        "payment_reference": payment_reference,
    }


async def sync_subscription_seats(*, organisation_id) -> None:
    """No-op: seats are billed on Paystack at invoice checkout, not via Lago.

    Membership changes still emit ``billing.seats_changed``; the next
    subscription invoice uses the current active seat count.
    """

    return None

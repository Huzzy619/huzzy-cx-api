"""Lago-backed plan catalog and organisation subscription lifecycle."""

import hashlib
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.billing.lago_client import (
    LagoAPIError,
    LagoClient,
    LagoUnavailableError,
    lago_configured,
)
from apps.billing.models import BillingCustomerLink, BillingPaymentIntent
from apps.billing.plan_catalog import (
    LEGACY_PLAN,
    PLAN_BY_CODE,
    PLAN_CATALOG,
    PlanSpec,
    plan_for_code,
)
from apps.billing.services.provision import ensure_billing_link, get_billing_link
from apps.common.db import atomic_core
from apps.common.exceptions import (
    InvalidTransitionError,
    ServiceUnavailableError,
    ValidationError,
)
from apps.common.outbox import write_outbox_event
from apps.identity.models import OrganisationMembership
from apps.organisations.models import Organisation

SEAT_FIXED_CHARGE_CODE = "kora_agent_seats"


def _plan_object(response: dict) -> dict:
    return response.get("plan") or {}


def _subscription_object(response: dict) -> dict:
    return response.get("subscription") or {}


def _subscription_plan_code(subscription: dict) -> str:
    plan = subscription.get("plan") or {}
    return str(plan.get("code") or subscription.get("plan_code") or "")


def _fixed_seat_charge(plan_or_subscription: dict) -> dict | None:
    charges = plan_or_subscription.get("fixed_charges") or []
    return next(
        (
            charge
            for charge in charges
            if str(charge.get("code") or "") == SEAT_FIXED_CHARGE_CODE
        ),
        None,
    )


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


def _seat_amount_cents(fixed_charge: dict) -> int:
    amount = (fixed_charge.get("properties") or {}).get("amount")
    if amount is None:
        raise LagoUnavailableError("The plan has no configured seat price.")
    return int(Decimal(str(amount)) * 100)


def _public_plan(spec: PlanSpec, remote: dict) -> dict:
    fixed_charge = _fixed_seat_charge(remote)
    if fixed_charge is None:
        raise LagoUnavailableError(
            f"The {spec.name} plan is missing its recurring seat charge."
        )
    currency = str(remote.get("amount_currency") or "").upper()
    if currency != "NGN":
        raise LagoUnavailableError(
            f"The {spec.name} plan is configured in an unsupported currency."
        )
    if str(remote.get("interval") or "").lower() != spec.interval:
        raise LagoUnavailableError(
            f"The {spec.name} plan has an unexpected billing interval."
        )
    seat_billed_monthly = bool(remote.get("bill_fixed_charges_monthly"))
    if spec.interval == "yearly" and not seat_billed_monthly:
        raise LagoUnavailableError(
            f"The {spec.name} annual plan does not bill seats monthly."
        )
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
        "seat_amount_cents": _seat_amount_cents(fixed_charge),
        "seat_billed_monthly": seat_billed_monthly,
        "max_seats": spec.max_seats,
        "rank": spec.rank,
        "features": list(spec.features),
        "entitlements": dict(spec.entitlements),
    }


async def public_plan_catalog(*, client: LagoClient | None = None) -> list[dict]:
    if client is None and not lago_configured():
        raise ServiceUnavailableError("Billing plans are not configured.")
    owns = client is None
    client = client or LagoClient()
    try:
        response = await client.list_plans()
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
            response = await client.get_plan(code=spec.code)
            remote = _plan_object(response) or remote_plans[spec.code]
            plans.append(_public_plan(spec, remote))
        return plans
    finally:
        if owns:
            await client.aclose()


async def _active_seat_count(*, organisation_id) -> int:
    return await OrganisationMembership.objects.filter(
        organisation_id=organisation_id,
        status=OrganisationMembership.Status.ACTIVE,
    ).acount()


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
    link.save(
        update_fields=[
            "pending_subscription_external_id",
            "pending_plan_code",
            "pending_change_key",
            "pending_effective_at",
            "pending_change_status",
            "updated_at",
        ]
    )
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
    link.pending_subscription_external_id = ""
    link.pending_plan_code = ""
    link.pending_change_key = ""
    link.pending_effective_at = None
    link.pending_change_status = ""
    link.cancel_at_period_end = False
    link.save(
        update_fields=[
            "external_subscription_id",
            "lago_subscription_id",
            "plan_code",
            "subscription_status",
            "pending_subscription_external_id",
            "pending_plan_code",
            "pending_change_key",
            "pending_effective_at",
            "pending_change_status",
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
        link.pending_subscription_external_id = ""
        link.pending_plan_code = ""
        link.pending_change_key = ""
        link.pending_effective_at = None
        link.pending_change_status = ""
        fields.extend(
            [
                "pending_subscription_external_id",
                "pending_plan_code",
                "pending_change_key",
                "pending_effective_at",
                "pending_change_status",
            ]
        )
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
        await reconcile_paid_subscription_for_external_id(
            external_id=link.pending_subscription_external_id
        )
        link = await BillingCustomerLink.objects.aget(pk=link.pk)
        if link.external_subscription_id != external_id:
            return True
        if link.pending_effective_at and link.pending_effective_at > timezone.now():
            await _set_legacy_after_termination(
                organisation_id=link.organisation_id,
                external_id=external_id,
                clear_pending=False,
            )
            return True
        if not lago_configured():
            raise ServiceUnavailableError(
                "Billing is not configured for subscription reconciliation."
            )
        client = LagoClient()
        try:
            pending = await _get_subscription_if_present(
                client=client,
                external_id=link.pending_subscription_external_id,
            )
            if pending:
                await client.terminate_subscription(
                    external_id=link.pending_subscription_external_id,
                    pending=str(pending.get("status") or "").lower() == "pending",
                )
        finally:
            await client.aclose()
        await _set_legacy_after_termination(
            organisation_id=link.organisation_id,
            external_id=external_id,
            clear_pending=True,
        )
        return True
    await _set_legacy_after_termination(
        organisation_id=link.organisation_id,
        external_id=external_id,
        clear_pending=True,
    )
    return True


async def reconcile_paid_subscription_invoice(
    *, organisation_id, lago_invoice_id: str
) -> bool:
    intent = await BillingPaymentIntent.objects.filter(
        organisation_id=organisation_id,
        lago_invoice_id=lago_invoice_id,
        purpose=BillingPaymentIntent.Purpose.INVOICE,
        status=BillingPaymentIntent.Status.SUCCEEDED,
    ).afirst()
    if intent is None:
        return False
    payment_payload = intent.provider_payload or {}
    if not (
        payment_payload.get("verify")
        or payment_payload.get("lago_payment_status") == "succeeded"
        or (
            intent.amount_cents == 0
            and (payment_payload.get("skipped") or payment_payload.get("stub"))
        )
    ):
        return False
    external_ids = (intent.provider_payload or {}).get(
        "lago_subscription_external_ids"
    ) or []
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

    client = LagoClient()
    try:
        subscription = await _get_subscription_if_present(
            client=client,
            external_id=link.pending_subscription_external_id,
        )
        if str(subscription.get("status") or "").lower() != "active":
            return False
        if link.external_subscription_id != link.pending_subscription_external_id:
            try:
                await client.terminate_subscription(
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
    finally:
        await client.aclose()
    return True


async def reconcile_paid_subscription_for_external_id(*, external_id: str) -> bool:
    intents = BillingPaymentIntent.objects.filter(
        purpose=BillingPaymentIntent.Purpose.INVOICE,
        status=BillingPaymentIntent.Status.SUCCEEDED,
    ).order_by("-updated_at")
    async for intent in intents:
        external_ids = (intent.provider_payload or {}).get(
            "lago_subscription_external_ids"
        ) or []
        if external_id in external_ids and intent.organisation_id is not None:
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
    seat_count: int,
) -> dict:
    try:
        existing = _subscription_object(
            await client.get_subscription(external_id=external_id)
        )
    except LagoAPIError as exc:
        if exc.status_code != 404:
            raise
        existing = {}
    plan = _plan_object(await client.get_plan(code=spec.code))
    seat_charge = _fixed_seat_charge(plan)
    if seat_charge is None:
        raise LagoUnavailableError(
            f"The {spec.name} plan is missing its recurring seat charge."
        )
    if existing:
        if _subscription_plan_code(existing) != spec.code:
            raise InvalidTransitionError(
                "The existing billing request has a different plan.",
                external_subscription_id=external_id,
            )
        subscription = existing
    else:
        response = await client.create_subscription(
            external_customer_id=link.external_customer_id,
            plan_code=spec.code,
            external_id=external_id,
            billing_time="anniversary",
            subscription_at=_isoformat(effective_at),
            name=f"Kora {spec.name}",
        )
        subscription = _subscription_object(response)
    await client.update_subscription_fixed_charge(
        external_id=external_id,
        code=SEAT_FIXED_CHARGE_CODE,
        units=seat_count,
        apply_units_immediately=True,
    )
    return subscription


async def change_plan(
    *,
    organisation: Organisation,
    plan_code: str,
    idempotency_key: str,
    client: LagoClient | None = None,
) -> dict:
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

    owns = client is None
    client = client or LagoClient()
    try:
        if link.pending_subscription_external_id and (
            link.pending_change_key != idempotency_key
            or link.pending_plan_code != plan_code
        ):
            raise InvalidTransitionError("A plan change is already in progress.")

        current_response = await _get_subscription_if_present(
            client=client, external_id=link.external_subscription_id
        )
        current_code = _subscription_plan_code(current_response) or link.plan_code
        current_spec = plan_for_code(current_code)
        if current_code == spec.code and not link.pending_subscription_external_id:
            return await subscription_snapshot(
                organisation=organisation, link=link, client=client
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
                organisation=organisation, link=link, client=client
            )

        if link.pending_effective_at and link.pending_change_key == idempotency_key:
            effective_at = link.pending_effective_at
        elif current_spec.rank == 0 or spec.rank > current_spec.rank:
            effective_at = timezone.now()
        else:
            effective_at = _parse_provider_datetime(
                current_response.get("current_billing_period_ending_at")
            )
            if effective_at is None or effective_at <= timezone.now():
                raise LagoUnavailableError(
                    "The billing service did not return a future renewal date. "
                    "The plan change cannot be scheduled safely."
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
        seat_count = await _active_seat_count(organisation_id=organisation.id)
        await _load_or_create_subscription(
            client=client,
            link=link,
            spec=spec,
            external_id=external_id,
            effective_at=effective_at,
            seat_count=seat_count,
        )

        is_immediate = effective_at <= timezone.now() + timedelta(seconds=5)
        if is_immediate:
            await _set_pending_status(
                organisation_id=organisation.id,
                status="awaiting_payment",
            )
        else:
            await client.update_subscription(
                external_id=link.external_subscription_id,
                ending_at=_isoformat(effective_at),
            )
            await _set_pending_status(
                organisation_id=organisation.id,
                status="scheduled",
            )
        return await subscription_snapshot(organisation=organisation, client=client)
    finally:
        if owns:
            await client.aclose()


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
    owns = client is None
    client = client or LagoClient()
    try:
        subscription = _subscription_object(
            await client.get_subscription(external_id=link.external_subscription_id)
        )
        effective_at = _parse_provider_datetime(
            subscription.get("current_billing_period_ending_at")
        )
        if effective_at is None:
            raise LagoUnavailableError(
                "The billing service did not return a renewal date. "
                "Cancellation was not scheduled."
            )
        await client.update_subscription(
            external_id=link.external_subscription_id,
            ending_at=_isoformat(effective_at),
        )
        link.cancel_at_period_end = True
        await link.asave(update_fields=["cancel_at_period_end", "updated_at"])
        return await subscription_snapshot(organisation=organisation, client=client)
    finally:
        if owns:
            await client.aclose()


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
    owns = client is None
    client = client or LagoClient()
    try:
        await client.update_subscription(
            external_id=link.external_subscription_id,
            ending_at=None,
        )
        link.cancel_at_period_end = False
        await link.asave(update_fields=["cancel_at_period_end", "updated_at"])
        return await subscription_snapshot(organisation=organisation, client=client)
    finally:
        if owns:
            await client.aclose()


async def subscription_snapshot(
    *,
    organisation: Organisation,
    link: BillingCustomerLink | None = None,
    client: LagoClient | None = None,
) -> dict:
    link = link or await get_billing_link(organisation=organisation)
    if link is None:
        spec = LEGACY_PLAN
        return _subscription_read(
            organisation=organisation,
            link=None,
            spec=spec,
            subscription={},
            seat_count=await _active_seat_count(organisation_id=organisation.id),
        )
    if client is None and not lago_configured():
        raise ServiceUnavailableError("Billing is not configured.")

    owns = client is None
    client = client or LagoClient()
    try:
        subscription = _subscription_object(
            await client.get_subscription(external_id=link.external_subscription_id)
        )
        current_status = str(subscription.get("status") or "").lower()
        if current_status in {"terminated", "cancelled", "canceled"}:
            old_external_id = link.external_subscription_id
            await reconcile_subscription_terminated(external_id=old_external_id)
            link = await BillingCustomerLink.objects.aget(pk=link.pk)
            if link.external_subscription_id != old_external_id:
                subscription = _subscription_object(
                    await client.get_subscription(
                        external_id=link.external_subscription_id
                    )
                )
                current_status = str(subscription.get("status") or "").lower()
            if link.plan_code == LEGACY_PLAN.code:
                subscription = {}
        actual_code = _subscription_plan_code(subscription)
        if (
            actual_code in PLAN_BY_CODE
            and actual_code != link.plan_code
            and current_status not in {"terminated", "cancelled", "canceled"}
        ):
            link.plan_code = actual_code
            await link.asave(update_fields=["plan_code", "updated_at"])
        spec = plan_for_code(actual_code or link.plan_code)

        seat_count = await _active_seat_count(organisation_id=organisation.id)
        checkout_url = None
        payment_reference = None
        if link.pending_subscription_external_id:
            intents = BillingPaymentIntent.objects.filter(
                organisation_id=organisation.id,
                purpose=BillingPaymentIntent.Purpose.INVOICE,
                status__in=[
                    BillingPaymentIntent.Status.CREATED,
                    BillingPaymentIntent.Status.PENDING,
                ],
            ).order_by("-created_at")
            async for intent in intents:
                external_ids = (intent.provider_payload or {}).get(
                    "lago_subscription_external_ids"
                ) or []
                if link.pending_subscription_external_id in external_ids:
                    checkout_url = intent.authorization_url or None
                    payment_reference = intent.reference
                    break
        return _subscription_read(
            organisation=organisation,
            link=link,
            spec=spec,
            subscription=subscription,
            seat_count=seat_count,
            checkout_url=checkout_url,
            payment_reference=payment_reference,
        )
    finally:
        if owns:
            await client.aclose()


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
    link = await BillingCustomerLink.objects.filter(
        organisation_id=organisation_id
    ).afirst()
    if link is None:
        return
    if not lago_configured():
        raise ServiceUnavailableError(
            "Billing is not configured for seat synchronization."
        )
    seat_count = await _active_seat_count(organisation_id=organisation_id)
    subscription_ids = [link.external_subscription_id]
    is_pending = [False]
    if link.pending_subscription_external_id:
        subscription_ids.append(link.pending_subscription_external_id)
        is_pending.append(True)

    async with LagoClient() as client:
        for external_id, pending in zip(subscription_ids, is_pending, strict=True):
            try:
                subscription = _subscription_object(
                    await client.get_subscription(external_id=external_id)
                )
            except LagoAPIError as exc:
                if exc.status_code == 404 and pending:
                    continue
                raise
            plan = subscription.get("plan") or {}
            charge = _fixed_seat_charge(plan)
            if charge is None:
                code = _subscription_plan_code(subscription)
                if plan_for_code(code).rank == 0:
                    continue
                raise LagoUnavailableError(
                    f"The {code} plan is missing its recurring seat charge."
                )
            current_units = charge.get("units")
            if (
                current_units is not None
                and int(Decimal(str(current_units))) == seat_count
            ):
                continue
            await client.update_subscription_fixed_charge(
                external_id=external_id,
                code=SEAT_FIXED_CHARGE_CODE,
                units=seat_count,
                apply_units_immediately=pending,
            )

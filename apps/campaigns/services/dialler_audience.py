"""Audience import, suppressions, opt-outs, and callback requests."""

import logging
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.db import IntegrityError
from django.db.models import Q
from django.http import Http404
from django.utils import timezone

from apps.campaigns.cache import campaigns_changed
from apps.campaigns.models import (
    CallbackRequest,
    CampaignAudience,
    CampaignContact,
    ContactPreference,
    OutboundCampaign,
    SuppressionEntry,
)
from apps.campaigns.services.dialler_common import _audit
from apps.common.db import atomic_core
from apps.common.exceptions import ValidationError
from apps.common.outbox import write_outbox_event
from apps.common.phone import normalise_phone, require_phone
from apps.common.tenancy import assert_same_organisation

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Audience staging
# ---------------------------------------------------------------------------


@atomic_core
def import_campaign_audience(
    *,
    organisation_id,
    campaign_id: UUID,
    name: str,
    contacts: list[dict[str, Any]],
    source_reference: str = "",
    consent_attested: bool = False,
    actor=None,
) -> CampaignAudience:
    if not consent_attested:
        raise ValidationError("Operator consent attestation is required.")
    attested_by_id = getattr(actor, "user_id", None) if actor is not None else None
    if not attested_by_id:
        raise ValidationError("A signed-in operator is required to attest consent.")
    locked = (
        OutboundCampaign.objects.select_for_update()
        .filter(pk=campaign_id, organisation_id=organisation_id)
        .first()
    )
    if locked is None:
        raise Http404
    if locked.status in {
        OutboundCampaign.Status.RUNNING,
        OutboundCampaign.Status.SCHEDULED,
        OutboundCampaign.Status.COMPLETED,
        OutboundCampaign.Status.CANCELLED,
    }:
        raise ValidationError(
            "Contacts can only be staged while the campaign is draft or approved.",
            current_status=locked.status,
        )

    existing_phones = set(locked.contacts.values_list("phone_number", flat=True))
    seen: set[str] = set()
    rows: list[dict] = []
    invalid = 0
    for entry in contacts:
        phone = normalise_phone(str(entry.get("phone_number") or ""))
        consent_ref = (entry.get("consent_ref") or "").strip()
        consent_at = entry.get("consent_at")
        consent_purpose = (entry.get("consent_purpose") or "").strip()
        time_zone = (entry.get("time_zone") or "").strip()
        try:
            ZoneInfo(time_zone)
            valid_zone = bool(time_zone)
        except ZoneInfoNotFoundError, ValueError:
            valid_zone = False
        if (
            not phone
            or phone in seen
            or phone in existing_phones
            or not consent_ref
            or consent_at is None
            or not timezone.is_aware(consent_at)
            or consent_at > timezone.now()
            or consent_purpose != locked.purpose
            or not valid_zone
        ):
            invalid += 1
            continue
        seen.add(phone)
        rows.append(
            {
                "phone_number": phone,
                "priority": int(entry.get("priority", 100) or 100),
                "consent_ref": consent_ref,
                "consent_at": consent_at,
                "consent_purpose": consent_purpose,
                "time_zone": time_zone,
                "attributes": entry.get("attributes") or None,
            }
        )

    audience = CampaignAudience.objects.create(
        organisation=locked.organisation,
        campaign=locked,
        name=name,
        status=CampaignAudience.Status.READY,
        source_reference=source_reference,
        consent_attested=True,
        consent_attested_by_id=attested_by_id,
        consent_attested_at=timezone.now(),
        total_contacts=len(rows),
        invalid_contacts=invalid,
    )

    try:
        CampaignContact.objects.bulk_create(
            [
                CampaignContact(
                    organisation=locked.organisation,
                    campaign=locked,
                    audience=audience,
                    phone_number=row["phone_number"],
                    priority=row["priority"],
                    consent_ref=row["consent_ref"],
                    consent_at=row["consent_at"],
                    consent_purpose=row["consent_purpose"],
                    time_zone=row["time_zone"],
                    attributes=row["attributes"],
                )
                for row in rows
            ],
            batch_size=500,
        )
    except IntegrityError:
        # Bulk create has no per-row conflict handling; a race with another
        # import would violate the unique constraint. Re-read the rejection.
        # In practice imports of one campaign are serialised by the row lock.
        invalid += locked.contacts.filter(phone_number__in=seen).count()
        audience.total_contacts = len(rows) - invalid
        audience.invalid_contacts = invalid
        audience.save(
            update_fields=["total_contacts", "invalid_contacts", "updated_at"]
        )
        raise

    write_outbox_event(
        organisation=locked.organisation,
        aggregate_type="campaign",
        aggregate_id=locked.id,
        event_type="campaign.audience_loaded",
        payload={
            "audience_id": str(audience.id),
            "contacts": len(rows),
            "consent_attested_by": str(attested_by_id or ""),
        },
    )
    _audit(
        locked.organisation,
        actor,
        "campaign.audience_loaded",
        locked,
        {
            "audience_id": str(audience.id),
            "contacts": len(rows),
            "invalid": invalid,
            "consent_attested": True,
            "consent_attested_by": str(attested_by_id or ""),
        },
    )
    return audience


# ---------------------------------------------------------------------------
# Consent and suppression
# ---------------------------------------------------------------------------


def _number_is_suppressed(organisation_id, phone_number: str, now=None) -> bool:
    now = now or timezone.now()
    if ContactPreference.objects.filter(
        organisation_id=organisation_id,
        phone_number=phone_number,
        allow_calls=False,
    ).exists():
        return True
    return (
        SuppressionEntry.objects.filter(
            organisation_id=organisation_id,
            phone_number=phone_number,
            is_active=True,
        )
        .filter(Q(expires_at__isnull=True) | Q(expires_at__gt=now))
        .exists()
    )


@atomic_core
def register_opt_out(
    *,
    organisation,
    phone_number: str,
    reason: str = "customer_request",
    source: str = "api",
    actor=None,
) -> ContactPreference:
    """Record a durable opt-out and stop the dialling engine for that number.

    Pending campaign contacts and callback requests for the number are
    finished/cancelled; an in-flight call is allowed to complete but will not
    be redialled.
    """
    phone = require_phone(phone_number)
    preference, _ = ContactPreference.objects.get_or_create(
        organisation=organisation,
        phone_number=phone,
        defaults={"allow_calls": True},
    )
    preference.allow_calls = False
    preference.opt_out_reason = reason
    preference.opt_out_source = source
    preference.opt_out_at = timezone.now()
    preference.save(
        update_fields=[
            "allow_calls",
            "opt_out_reason",
            "opt_out_source",
            "opt_out_at",
            "updated_at",
        ]
    )

    CampaignContact.objects.filter(
        organisation=organisation,
        phone_number=phone,
        status__in=[
            CampaignContact.Status.PENDING,
            CampaignContact.Status.DIALING,
        ],
    ).update(
        status=CampaignContact.Status.FINISHED,
        finished_reason="opted_out",
        updated_at=timezone.now(),
    )
    # ``update`` sends no signal; the cached campaign progress must refresh.
    campaigns_changed(organisation.id)
    CallbackRequest.objects.filter(
        organisation=organisation,
        phone_number=phone,
        status__in=[
            CallbackRequest.Status.REQUESTED,
            CallbackRequest.Status.SCHEDULED,
        ],
    ).update(
        status=CallbackRequest.Status.CANCELLED,
        cancel_reason="opted_out",
        cancelled_at=timezone.now(),
        updated_at=timezone.now(),
    )

    write_outbox_event(
        organisation=organisation,
        aggregate_type="contact_preference",
        aggregate_id=preference.id,
        event_type="contact.opted_out",
        payload={"phone_number": phone, "reason": reason, "source": source},
    )
    _audit(
        organisation,
        actor,
        "contact.opted_out",
        preference,
        {"phone_number": phone, "reason": reason, "source": source},
        resource_type="contact_preference",
    )
    return preference


@atomic_core
def add_suppression(
    *,
    organisation,
    phone_number: str,
    reason: str = "",
    source: str = "api",
    expires_at=None,
    actor=None,
) -> SuppressionEntry:
    phone = require_phone(phone_number)
    entry, created = SuppressionEntry.objects.get_or_create(
        organisation=organisation,
        phone_number=phone,
        defaults={
            "reason": reason,
            "source": source,
            "expires_at": expires_at,
            "is_active": True,
        },
    )
    if not created:
        if expires_at is not None:
            entry.expires_at = expires_at
        if reason:
            entry.reason = reason
        entry.source = source
        entry.is_active = True
        entry.save(
            update_fields=[
                "reason",
                "source",
                "expires_at",
                "is_active",
                "updated_at",
            ]
        )
    write_outbox_event(
        organisation=organisation,
        aggregate_type="suppression_entry",
        aggregate_id=entry.id,
        event_type="suppression.added",
        payload={"phone_number": phone, "reason": reason},
    )
    _audit(
        organisation,
        actor,
        "suppression.added",
        entry,
        {"phone_number": phone, "reason": reason},
        resource_type="suppression_entry",
    )
    return entry


async def lift_suppression(*, organisation, phone_number: str, actor=None) -> bool:
    phone = require_phone(phone_number)
    updated = await SuppressionEntry.objects.filter(
        organisation=organisation, phone_number=phone, is_active=True
    ).aupdate(is_active=False, updated_at=timezone.now())
    if updated:
        from apps.audit.models import arecord_audit_event

        actor_type = "user" if actor is not None else "system"
        actor_id = ""
        if actor is not None:
            actor_id = str(
                getattr(actor, "user_id", None) or getattr(actor, "id", "") or ""
            )
        await arecord_audit_event(
            organisation=organisation,
            actor_type=actor_type,
            actor_id=actor_id,
            action="suppression.lifted",
            resource_type="suppression_entry",
            metadata={"phone_number": phone},
        )
    return updated > 0


# ---------------------------------------------------------------------------
# Callback requests
# ---------------------------------------------------------------------------


@atomic_core
def create_callback_request(
    *,
    organisation,
    channel_connection,
    phone_number: str,
    contact_centre=None,
    queue=None,
    voice_agent=None,
    interaction=None,
    callback_reason: str = "",
    preferred_at=None,
    expires_at=None,
    requested_by=None,
    actor=None,
) -> CallbackRequest:
    contact_centre = contact_centre or channel_connection.contact_centre
    assert_same_organisation(
        organisation=organisation,
        objects=[
            ("contact_centre", contact_centre),
            ("channel_connection", channel_connection),
            ("queue", queue),
            ("voice_agent", voice_agent),
            ("interaction", interaction),
        ],
    )
    phone = require_phone(phone_number, "A valid phone number is required.")
    callback = CallbackRequest.objects.create(
        organisation=organisation,
        interaction=interaction,
        contact_centre=contact_centre,
        channel_connection=channel_connection,
        queue=queue,
        voice_agent=voice_agent,
        phone_number=phone,
        callback_reason=callback_reason,
        status=(
            CallbackRequest.Status.SCHEDULED
            if preferred_at and preferred_at > timezone.now()
            else CallbackRequest.Status.REQUESTED
        ),
        preferred_at=preferred_at,
        expires_at=expires_at,
        requested_by=requested_by,
    )
    write_outbox_event(
        organisation=organisation,
        aggregate_type="callback_request",
        aggregate_id=callback.id,
        event_type="callback.requested",
        payload={
            "phone_number": phone,
            "preferred_at": preferred_at.isoformat() if preferred_at else None,
        },
    )
    _audit(
        organisation,
        actor or requested_by,
        "callback.requested",
        callback,
        {"phone_number": phone},
        resource_type="callback_request",
    )
    return callback


@atomic_core
def cancel_callback(
    *, callback: CallbackRequest, reason: str = "", actor=None
) -> CallbackRequest:
    locked = CallbackRequest.objects.select_for_update().get(pk=callback.pk)
    if locked.status in {
        CallbackRequest.Status.COMPLETED,
        CallbackRequest.Status.CANCELLED,
    }:
        return locked
    locked.status = CallbackRequest.Status.CANCELLED
    locked.cancelled_at = timezone.now()
    locked.cancel_reason = reason
    locked.save(update_fields=["status", "cancelled_at", "cancel_reason", "updated_at"])
    write_outbox_event(
        organisation=locked.organisation,
        aggregate_type="callback_request",
        aggregate_id=locked.id,
        event_type="callback.cancelled",
        payload={"reason": reason},
    )
    _audit(
        locked.organisation,
        actor,
        "callback.cancelled",
        locked,
        {"reason": reason},
        resource_type="callback_request",
    )
    return locked

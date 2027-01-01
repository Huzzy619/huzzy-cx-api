"""Add or remove one campaign contact without a CSV.

Adding runs the same per-row rule as the CSV importer (``check_contact``):
phone normalisation, duplicate in the campaign, consent reference and date,
time zone, then opt-out or suppression. Hand-added contacts join one audience
per campaign ("Added one by one", source ``manual``) so the audience table
stays readable; each add is audited with the operator who confirmed consent.
"""

from __future__ import annotations

from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone

from apps.campaigns.models import (
    CampaignAudience,
    CampaignContact,
    DialAttempt,
    OutboundCampaign,
)
from apps.campaigns.services.audience.csv_import import (
    _parse_consent_at,
    check_contact,
)
from apps.campaigns.services.dialling.common import _audit
from apps.campaigns.services.dialling.eligibility import blocked_numbers
from apps.common.db import atomic_core
from apps.common.exceptions import KoraError, NotFoundError, ValidationError
from apps.common.outbox import write_outbox_event
from apps.common.phone import normalise_phone

MANUAL_SOURCE = "manual"
MANUAL_NAME = "Added one by one"
EDITABLE = {OutboundCampaign.Status.DRAFT, OutboundCampaign.Status.APPROVED}


class DuplicateContactError(KoraError):
    code = "duplicate_contact"
    http_status = 409


def _locked_campaign(organisation_id, campaign_id, verb: str) -> OutboundCampaign:
    campaign = (
        OutboundCampaign.objects.select_for_update()
        .filter(pk=campaign_id, organisation_id=organisation_id)
        .first()
    )
    if campaign is None:
        raise NotFoundError("Campaign not found.")

    if campaign.status not in EDITABLE:
        raise ValidationError(
            f"Contacts can only be {verb} while the campaign is draft or approved.",
            current_status=campaign.status,
        )

    return campaign


def _reject(reason: str, *, phone: str, consent_ref: str) -> None:
    """Raise the reason as an error on the form field that caused it."""

    if reason == "invalid_phone":
        raise ValidationError(
            "Enter a valid phone number, including the country code "
            "(e.g. +2348012345678).",
            field="phone_number",
        )

    if reason == "duplicate":
        raise DuplicateContactError(
            f"{phone} is already in this campaign.", field="phone_number"
        )

    if reason == "missing_consent" and not consent_ref:
        raise ValidationError(
            "Add the consent reference: where this person's consent evidence lives.",
            field="consent_ref",
        )

    if reason == "missing_consent":
        raise ValidationError(
            "The consent date must be a real date (YYYY-MM-DD) that is not "
            "in the future.",
            field="consent_at",
        )

    if reason == "invalid_time_zone":
        raise ValidationError(
            "Choose a valid time zone, e.g. Africa/Lagos.", field="time_zone"
        )

    if reason == "suppressed":
        raise ValidationError(
            f"{phone} has opted out or is on the suppression list, "
            "so it can't be added.",
            field="phone_number",
        )


@atomic_core
def add_contact(
    *,
    organisation_id,
    campaign_id,
    phone_number: str,
    name: str,
    consent_ref: str,
    consent_at: str,
    time_zone: str,
    consent_attested: bool,
    actor,
) -> CampaignContact:
    """Add one person to a campaign by hand.

    They get the same checks as an imported row. Everyone added by hand shares one
    audience per campaign. The insert has its own savepoint, so a number added by
    someone else at the same moment gives a clear error.
    """

    if not consent_attested:
        raise ValidationError(
            "Confirm that this person has documented consent for this campaign.",
            field="consent_attested",
        )

    attested_by_id = getattr(actor, "user_id", None)
    if not attested_by_id:
        raise ValidationError("A signed-in operator is required to attest consent.")

    campaign = _locked_campaign(organisation_id, campaign_id, "added")

    phone = normalise_phone(phone_number)
    consent_ref = (consent_ref or "").strip()
    zone = (time_zone or "").strip()
    attested_at = timezone.now()
    when = _parse_consent_at(consent_at, attested_at)

    existing = (
        set(
            campaign.contacts.filter(phone_number=phone).values_list(
                "phone_number", flat=True
            )
        )
        if phone
        else set()
    )

    blocked = blocked_numbers(organisation_id, {phone}) if phone else set()
    reason = check_contact(
        phone=phone,
        consent_ref=consent_ref,
        consent_at=when,
        zone=zone,
        seen=set(),
        existing=existing,
        blocked=blocked,
    )

    _reject(reason, phone=phone, consent_ref=consent_ref)

    audience = (
        CampaignAudience.objects.filter(
            campaign=campaign, source_reference=MANUAL_SOURCE
        )
        .order_by("created_at")
        .first()
    )
    if audience is None:
        audience = CampaignAudience.objects.create(
            organisation_id=organisation_id,
            campaign=campaign,
            name=MANUAL_NAME,
            status=CampaignAudience.Status.READY,
            source_reference=MANUAL_SOURCE,
            consent_attested=True,
            consent_attested_by_id=attested_by_id,
            consent_attested_at=attested_at,
        )

    name = (name or "").strip()[:200]

    try:
        with transaction.atomic():
            contact = CampaignContact.objects.create(
                organisation_id=organisation_id,
                campaign=campaign,
                audience=audience,
                phone_number=phone,
                consent_ref=consent_ref[:255],
                consent_at=when,
                consent_purpose=campaign.purpose,
                time_zone=zone,
                attributes={"name": name} if name else None,
            )
    except IntegrityError as exc:
        raise DuplicateContactError(
            f"{phone} is already in this campaign.", field="phone_number"
        ) from exc

    CampaignAudience.objects.filter(pk=audience.pk).update(
        total_contacts=F("total_contacts") + 1, updated_at=timezone.now()
    )

    metadata = {
        "contact_id": str(contact.id),
        "audience_id": str(audience.id),
        "phone_number": phone,
        "consent_attested_by": str(attested_by_id),
    }

    write_outbox_event(
        organisation=organisation_id,
        aggregate_type="campaign",
        aggregate_id=campaign.id,
        event_type="campaign.contact_added",
        payload=metadata,
    )

    _audit(campaign.organisation, actor, "campaign.contact_added", campaign, metadata)

    return contact


@atomic_core
def remove_contact(*, organisation_id, campaign_id, contact_id, actor) -> None:
    campaign = _locked_campaign(organisation_id, campaign_id, "removed")
    contact = (
        CampaignContact.objects.select_for_update()
        .filter(pk=contact_id, campaign=campaign)
        .first()
    )
    if contact is None:
        raise NotFoundError("Contact not found.")

    called = (
        contact.attempt_count
        or contact.status != CampaignContact.Status.PENDING
        or DialAttempt.objects.filter(campaign_contact=contact).exists()
    )
    if called:
        raise ValidationError(
            "This contact has already been called, so it stays in the campaign "
            "for the record."
        )

    if contact.audience_id:
        CampaignAudience.objects.filter(
            pk=contact.audience_id, total_contacts__gt=0
        ).update(total_contacts=F("total_contacts") - 1, updated_at=timezone.now())

    metadata = {"contact_id": str(contact.id), "phone_number": contact.phone_number}
    contact.delete()
    _audit(campaign.organisation, actor, "campaign.contact_removed", campaign, metadata)

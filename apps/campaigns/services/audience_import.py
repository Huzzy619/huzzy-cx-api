"""CSV audience import (S32, STUDIO-61): map columns, validate, stage, commit.

The upload is parsed row by row with the csv module. Rows are sorted into one
outcome each, in this order: invalid phone, duplicate (in the file or already in
the campaign), missing consent reference, invalid time zone (counted as
invalid), opt-out or suppression match, otherwise valid. Only valid rows are
imported; every rejected row goes to a downloadable error file with its reason.

Columns come from ``audience_columns`` (shared with the template and the web).
A header that is exactly a column key maps itself when the mapping leaves that
key out, and the template's example row is skipped. ``check_contact`` is the
per-row rule, reused by the single-contact add.
"""

from __future__ import annotations

import csv
import io
import logging
import time
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from asgiref.sync import sync_to_async
from django.db.models import Q
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime

from apps.campaigns.models import (
    AudienceImport,
    ContactPreference,
    OutboundCampaign,
    SuppressionEntry,
)
from apps.campaigns.services import audience_columns
from apps.campaigns.services.dialler_audience import import_campaign_audience
from apps.common.exceptions import NotFoundError, ValidationError
from apps.common.phone import normalise_phone

logger = logging.getLogger(__name__)

MAX_BYTES = 5 * 1024 * 1024
MAX_ROWS = 50_000
RETENTION = timedelta(days=7)
REPORT_SAMPLE = 200

REASONS = {
    "invalid_phone": "Invalid phone number",
    "duplicate": "Duplicate phone number",
    "missing_consent": "Missing consent reference",
    "invalid_time_zone": "Invalid time zone",
    "suppressed": "Opted out or suppressed",
}

MAPPABLE = audience_columns.KEYS


def _zone_ok(name: str) -> bool:
    if not name:
        return False
    try:
        ZoneInfo(name)
    except ZoneInfoNotFoundError, ValueError:
        return False
    return True


def _parse_consent_at(raw: str, fallback: datetime) -> datetime | None:
    raw = (raw or "").strip()
    if not raw:
        return fallback
    value = parse_datetime(raw)
    if value is None:
        day = parse_date(raw)
        if day is None:
            return None
        value = datetime(day.year, day.month, day.day)
    if timezone.is_naive(value):
        value = timezone.make_aware(value, ZoneInfo("UTC"))
    return value


def check_contact(
    *,
    phone: str,
    consent_ref: str,
    consent_at: datetime | None,
    zone: str,
    seen: set[str],
    existing: set[str],
    blocked: set[str],
) -> str:
    """Return the first rejection reason for one contact, or "" when valid."""
    if not phone:
        return "invalid_phone"
    if phone in seen or phone in existing:
        return "duplicate"
    if not consent_ref or consent_at is None or consent_at > timezone.now():
        return "missing_consent"
    if not _zone_ok(zone):
        return "invalid_time_zone"
    if phone in blocked:
        return "suppressed"
    return ""


def _blocked_numbers(organisation_id, phones: set[str]) -> set[str]:
    now = timezone.now()
    opted = set(
        ContactPreference.objects.filter(
            organisation_id=organisation_id,
            phone_number__in=phones,
            allow_calls=False,
        ).values_list("phone_number", flat=True)
    )
    suppressed = set(
        SuppressionEntry.objects.filter(
            organisation_id=organisation_id,
            phone_number__in=phones,
            is_active=True,
        )
        .filter(Q(expires_at__isnull=True) | Q(expires_at__gt=now))
        .values_list("phone_number", flat=True)
    )
    return opted | suppressed


def _validate(
    *,
    campaign: OutboundCampaign,
    content: bytes,
    file_name: str,
    mapping: dict[str, Any],
    default_time_zone: str,
    actor_user_id,
) -> AudienceImport:
    started = time.monotonic()
    if len(content) > MAX_BYTES:
        raise ValidationError(
            "The file is larger than 5 MB. Split it and import each part."
        )
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValidationError("The file must be UTF-8 encoded CSV.") from exc
    reader = csv.DictReader(io.StringIO(text))
    headers = [h.strip() for h in (reader.fieldnames or []) if h is not None]
    if not headers:
        raise ValidationError("The CSV needs a header row.")
    reader.fieldnames = headers

    # A key the mapping leaves out maps to a header with exactly that name
    # (the template's headings); an explicit "" means "not in this file".
    columns = {
        key: str(
            mapping[key] if key in mapping else (key if key in headers else "")
        ).strip()
        for key in MAPPABLE
    }
    custom = [str(c).strip() for c in (mapping.get("custom") or []) if str(c).strip()]
    if not columns["phone_number"]:
        raise ValidationError("Map a column to the phone number.")
    if not columns["consent_ref"]:
        raise ValidationError("Map a column to the consent reference.")
    unknown = [c for c in [*columns.values(), *custom] if c and c not in headers]
    if unknown:
        raise ValidationError(f"Column(s) not in the file: {', '.join(unknown)}.")
    default_zone = (default_time_zone or "").strip()
    if not columns["time_zone"] and not _zone_ok(default_zone):
        raise ValidationError("Map a time zone column or choose a valid default.")

    existing = set(campaign.contacts.values_list("phone_number", flat=True))
    attested_at = timezone.now()
    parsed: list[dict[str, Any]] = []
    examples = 0
    for index, row in enumerate(reader, start=2):
        if index - 1 > MAX_ROWS:
            raise ValidationError(f"The file has more than {MAX_ROWS:,} rows.")
        if not any(
            (value or "").strip() for value in row.values() if isinstance(value, str)
        ):
            continue
        if audience_columns.is_example_row(str(row.get(columns["consent_ref"]) or "")):
            examples += 1
            continue
        parsed.append({"line": index, "row": row})

    phones = {
        normalise_phone(str(item["row"].get(columns["phone_number"]) or ""))
        for item in parsed
    }
    blocked = _blocked_numbers(campaign.organisation_id, {p for p in phones if p})

    counts = {key: 0 for key in REASONS}
    seen: set[str] = set()
    staged: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    for item in parsed:
        row = item["row"]

        def cell(key: str, row: dict = row) -> str:
            column = columns[key]
            return str(row.get(column) or "").strip() if column else ""

        raw_phone = cell("phone_number")
        phone = normalise_phone(raw_phone)
        zone = cell("time_zone") or default_zone
        consent_at = _parse_consent_at(cell("consent_at"), attested_at)
        reason = check_contact(
            phone=phone,
            consent_ref=cell("consent_ref"),
            consent_at=consent_at,
            zone=zone,
            seen=seen,
            existing=existing,
            blocked=blocked,
        )
        if phone:
            seen.add(phone)
        if reason:
            counts[reason] += 1
            rejected.append(
                {"line": item["line"], "phone": raw_phone, "reason": reason, "row": row}
            )
            continue
        attributes = {c: str(row.get(c) or "") for c in custom}
        if cell("name"):
            attributes["name"] = cell("name")
        staged.append(
            {
                "phone_number": phone,
                "consent_ref": cell("consent_ref"),
                "consent_at": consent_at.isoformat(),
                "time_zone": zone,
                "attributes": attributes,
            }
        )

    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["line", *headers, "error"])
    for item in rejected:
        writer.writerow(
            [
                item["line"],
                *[item["row"].get(h, "") for h in headers],
                REASONS[item["reason"]],
            ]
        )

    invalid = counts["invalid_phone"] + counts["invalid_time_zone"]
    report = {
        "headers": headers,
        "reasons": {key: counts[key] for key in REASONS},
        "rows": [
            {
                "line": r["line"],
                "phone": r["phone"],
                "reason": r["reason"],
                "label": REASONS[r["reason"]],
            }
            for r in rejected[:REPORT_SAMPLE]
        ],
        "consent_at_source": "column" if columns["consent_at"] else "attestation_time",
        "example_rows_skipped": examples,
    }
    duration = int((time.monotonic() - started) * 1000)
    row = AudienceImport.objects.create(
        organisation_id=campaign.organisation_id,
        campaign=campaign,
        created_by_id=actor_user_id,
        file_name=(file_name or "")[:255],
        mapping={**columns, "custom": custom, "default_time_zone": default_zone},
        total_rows=len(parsed),
        valid_rows=len(staged),
        invalid_rows=invalid,
        duplicate_rows=counts["duplicate"],
        missing_consent_rows=counts["missing_consent"],
        suppressed_rows=counts["suppressed"],
        report=report,
        staged_contacts=staged,
        error_csv=out.getvalue() if rejected else "",
        duration_ms=duration,
        expires_at=timezone.now() + RETENTION,
    )
    logger.info(
        "campaign audience import validated "
        "campaign=%s rows=%s valid=%s reasons=%s ms=%s",
        campaign.id,
        len(parsed),
        len(staged),
        counts,
        duration,
    )
    return row


async def validate_import(
    *,
    organisation_id,
    campaign_id,
    content: bytes,
    file_name: str,
    mapping: dict,
    default_time_zone: str,
    actor,
) -> AudienceImport:
    campaign = await OutboundCampaign.objects.filter(
        pk=campaign_id, organisation_id=organisation_id
    ).afirst()
    if campaign is None:
        raise NotFoundError("Campaign not found.")
    if campaign.status not in {
        OutboundCampaign.Status.DRAFT,
        OutboundCampaign.Status.APPROVED,
    }:
        raise ValidationError(
            "Contacts can only be imported while the campaign is draft or approved."
        )
    return await sync_to_async(_validate, thread_sensitive=True)(
        campaign=campaign,
        content=content,
        file_name=file_name,
        mapping=mapping,
        default_time_zone=default_time_zone,
        actor_user_id=getattr(actor, "user_id", None),
    )


async def load_import(*, organisation_id, campaign_id, import_id) -> AudienceImport:
    row = await AudienceImport.objects.filter(
        pk=import_id, organisation_id=organisation_id, campaign_id=campaign_id
    ).afirst()
    if row is None:
        raise NotFoundError("Import not found.")
    if row.expires_at <= timezone.now() and row.status != AudienceImport.Status.EXPIRED:
        await _expire(row)
    return row


async def commit_import(
    *, organisation_id, campaign_id, import_id, name: str, consent_attested: bool, actor
) -> AudienceImport:
    row = await load_import(
        organisation_id=organisation_id, campaign_id=campaign_id, import_id=import_id
    )
    if row.status == AudienceImport.Status.IMPORTED:
        raise ValidationError("This file has already been imported.")
    if row.status == AudienceImport.Status.EXPIRED:
        raise ValidationError("This upload has expired. Upload the file again.")
    if not row.staged_contacts:
        raise ValidationError("No valid rows to import.")
    campaign = await OutboundCampaign.objects.aget(pk=campaign_id)
    contacts = [
        {
            "phone_number": item["phone_number"],
            "priority": 100,
            "consent_ref": item["consent_ref"],
            "consent_at": parse_datetime(item["consent_at"]),
            "consent_purpose": campaign.purpose,
            "time_zone": item["time_zone"],
            "attributes": item.get("attributes") or None,
        }
        for item in row.staged_contacts
    ]
    audience = await import_campaign_audience(
        organisation_id=organisation_id,
        campaign_id=campaign_id,
        name=(name or row.file_name or "CSV import")[:120],
        contacts=contacts,
        source_reference=f"csv:{row.file_name}"[:200],
        consent_attested=consent_attested,
        actor=actor,
    )
    row.audience_id = audience.id
    row.status = AudienceImport.Status.IMPORTED
    row.imported_at = timezone.now()
    row.staged_contacts = []
    await row.asave(
        update_fields=[
            "audience",
            "status",
            "imported_at",
            "staged_contacts",
            "updated_at",
        ]
    )
    return row


async def _expire(row: AudienceImport) -> None:
    row.status = AudienceImport.Status.EXPIRED
    row.staged_contacts = []
    row.error_csv = ""
    await row.asave(
        update_fields=["status", "staged_contacts", "error_csv", "updated_at"]
    )


def purge_expired_imports() -> int:
    """Drop staged rows and error files older than 7 days (S32 retention)."""
    return (
        AudienceImport.objects.filter(expires_at__lte=timezone.now())
        .exclude(status=AudienceImport.Status.EXPIRED)
        .update(status=AudienceImport.Status.EXPIRED, staged_contacts=[], error_csv="")
    )


def import_body(row: AudienceImport) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "campaign_id": str(row.campaign_id),
        "audience_id": str(row.audience_id) if row.audience_id else None,
        "file_name": row.file_name,
        "status": row.status,
        "mapping": row.mapping,
        "total_rows": row.total_rows,
        "valid_rows": row.valid_rows,
        "invalid_rows": row.invalid_rows,
        "duplicate_rows": row.duplicate_rows,
        "missing_consent_rows": row.missing_consent_rows,
        "suppressed_rows": row.suppressed_rows,
        "report": row.report,
        "has_error_file": bool(row.error_csv),
        "created_at": row.created_at.isoformat(),
        "imported_at": row.imported_at.isoformat() if row.imported_at else None,
        "expires_at": row.expires_at.isoformat(),
    }

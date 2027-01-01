"""The audience CSV columns: one definition for the importer, template and UI.

The importer maps file headers onto these keys, the downloadable template uses
the keys as its header row, and the web reads the labels and hints from the
columns route. A file filled in under the template headings maps itself.
"""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass


@dataclass(frozen=True)
class AudienceColumn:
    key: str
    label: str
    required: bool
    hint: str
    example: str


# Left in the template's example row. Rows with this consent reference are
# skipped by the importer, so the example never becomes a contact.
EXAMPLE_MARKER = "EXAMPLE-delete-this-row"

COLUMNS: tuple[AudienceColumn, ...] = (
    AudienceColumn(
        "phone_number",
        "Phone number",
        True,
        "With country code, e.g. +2348012345678",
        "+2348012345678",
    ),
    AudienceColumn("name", "Name", False, "Optional", "Ada Obi"),
    AudienceColumn(
        "consent_ref",
        "Consent reference",
        True,
        "Where the consent evidence lives, e.g. a form or recording ID",
        EXAMPLE_MARKER,
    ),
    AudienceColumn(
        "consent_at",
        "Consent date",
        False,
        "YYYY-MM-DD. Blank uses the time you confirm consent",
        "2026-01-15",
    ),
    AudienceColumn(
        "time_zone",
        "Time zone",
        False,
        "IANA name, e.g. Africa/Lagos. Blank uses the default time zone",
        "Africa/Lagos",
    ),
)

KEYS: tuple[str, ...] = tuple(column.key for column in COLUMNS)
REQUIRED: tuple[str, ...] = tuple(c.key for c in COLUMNS if c.required)
TEMPLATE_FILE_NAME = "kora-audience-template.csv"


def is_example_row(consent_ref: str) -> bool:
    return (consent_ref or "").strip().lower() == EXAMPLE_MARKER.lower()


def template_csv() -> str:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(KEYS)
    writer.writerow([column.example for column in COLUMNS])

    return out.getvalue()


def columns_body() -> dict:
    return {
        "columns": [
            {
                "key": c.key,
                "label": c.label,
                "required": c.required,
                "hint": c.hint,
                "example": c.example,
            }
            for c in COLUMNS
        ],
        "example_marker": EXAMPLE_MARKER,
        "file_name": TEMPLATE_FILE_NAME,
    }

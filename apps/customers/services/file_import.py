"""Bring customers in from a spreadsheet saved as CSV.

The same file is sent twice: first to check it (nothing is saved), then to
import it. Phone numbers decide who is new and who is updated. A blank cell
never clears what Kora already has.
"""

import csv
import io
import json
from dataclasses import dataclass, field

from django.core.exceptions import ValidationError as InvalidValue
from django.core.validators import validate_email

from apps.audit.models import record_audit_event
from apps.common.db import atomic_core
from apps.common.exceptions import ValidationError
from apps.common.phone import normalise_phone
from apps.customers.models import Customer, CustomerIdentifier
from apps.organisations.models import Organisation

MAX_BYTES = 5 * 1024 * 1024
MAX_ROWS = 20_000
_BATCH = 1_000
_SHOWN = 100

# One definition for the importer, the template and the screen.
COLUMNS = (
    {
        "key": "phone",
        "label": "Phone number",
        "required": True,
        "hint": "The number they call or message from",
        "example": "+2348012345678",
        "also": {"phonenumber", "mobile", "mobilenumber", "telephone", "tel", "msisdn"},
    },
    {
        "key": "name",
        "label": "Name",
        "required": False,
        "hint": "Their full name",
        "example": "Ada Obi (example, delete this row)",
        "also": {"fullname", "customername", "displayname", "customer"},
    },
    {
        "key": "email",
        "label": "Email",
        "required": False,
        "hint": "Their email address",
        "example": "ada@example.com",
        "also": {"emailaddress", "mail"},
    },
    {
        "key": "customer_number",
        "label": "Customer number",
        "required": False,
        "hint": "The number you know them by, such as an account number",
        "example": "CUS-1042",
        "also": {"customerid", "customerno", "accountnumber", "reference", "id"},
    },
)
_EXAMPLE = COLUMNS[1]["example"]


@dataclass
class _Row:
    line: int
    phone: str
    name: str = ""
    email: str = ""
    customer_number: str = ""


@dataclass
class _Read:
    headers: list[str]
    columns: dict[str, str]
    rows: list[_Row] = field(default_factory=list)
    problems: list[dict] = field(default_factory=list)


def chosen_columns(raw: str) -> dict[str, str]:
    """The person's own choice of columns, sent as JSON."""

    try:
        chosen = json.loads(raw or "{}")
    except ValueError as exc:
        raise ValidationError("The chosen columns must be JSON.") from exc

    if not isinstance(chosen, dict):
        raise ValidationError("The chosen columns must be JSON.")

    keys = {column["key"] for column in COLUMNS}
    return {key: str(value or "") for key, value in chosen.items() if key in keys}


def template_csv() -> str:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow([column["label"] for column in COLUMNS])
    writer.writerow([column["example"] for column in COLUMNS])

    return out.getvalue()


@atomic_core
def import_customers(
    *,
    organisation_id,
    user_id,
    content: bytes,
    columns: dict[str, str] | None = None,
    check_only: bool,
) -> dict:
    # One import at a time, so two files can't add the same number twice.
    organisation = Organisation.objects.select_for_update().get(pk=organisation_id)
    read = _read(content, columns or {}, organisation.country_code)
    known = _known(organisation_id, [row.phone for row in read.rows])
    new = [row for row in read.rows if row.phone not in known]
    found = [row for row in read.rows if row.phone in known]

    if not check_only:
        _add(organisation_id, new)
        _update(found, known)

        record_audit_event(
            organisation=organisation,
            actor_type="user",
            actor_id=str(user_id),
            action="customers.imported",
            resource_type="organisation",
            resource_id=str(organisation_id),
            metadata={"added": len(new), "updated": len(found)},
        )

    return {
        "headers": read.headers,
        "columns": read.columns,
        "new": len(new),
        "updated": len(found),
        "skipped": len(read.problems),
        "problems": read.problems[:_SHOWN],
        "problem_file": _problem_file(read),
        "imported": not check_only,
    }


# --- Reading the file ----------------------------------------------------------


def _read(content: bytes, chosen: dict[str, str], country: str) -> _Read:
    """Read a customer file into rows and problems.

    Files with semicolons, as Excel saves in some countries, are recognised from
    the first line. An Excel file is told apart by its first bytes, so the person
    gets advice instead of nonsense rows.
    """

    if len(content) > MAX_BYTES:
        raise ValidationError(
            "The file is larger than 5 MB. Split it and import each part."
        )

    if content[:2] == b"PK":
        raise ValidationError(
            "This looks like an Excel file. In Excel, choose Save As and pick CSV."
        )

    text = _text(content)
    first_line = text.split("\n", 1)[0]
    delimiter = ";" if first_line.count(";") > first_line.count(",") else ","
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)

    try:
        headers = [cell.strip() for cell in next(reader, [])]
        if not any(headers):
            raise ValidationError("The first row must hold the column names.")

        read = _Read(headers=headers, columns=_columns(headers, chosen))
        if read.columns["phone"]:
            _read_rows(reader, read, country)
    except csv.Error as exc:
        raise ValidationError("This file could not be read as CSV.") from exc

    return read


def _text(content: bytes) -> str:
    try:
        return content.decode("utf-8-sig")
    except UnicodeDecodeError:
        # What older versions of Excel save.
        return content.decode("cp1252", errors="replace")


def _columns(headers: list[str], chosen: dict[str, str]) -> dict[str, str]:
    """The header for each of our columns: the person's choice, else a match."""

    plain = {_plain(header): header for header in reversed(headers) if header}
    columns = {}
    for column in COLUMNS:
        key = column["key"]
        if key in chosen:
            if chosen[key] and chosen[key] not in headers:
                raise ValidationError(f"“{chosen[key]}” is not a column in this file.")

            columns[key] = chosen[key]
            continue

        names = [_plain(key), _plain(column["label"]), *sorted(column["also"])]
        columns[key] = next((plain[name] for name in names if name in plain), "")

    return columns


def _plain(value: str) -> str:
    return "".join(ch for ch in value.lower() if ch.isalnum())


def _read_rows(reader, read: _Read, country: str) -> None:
    """Read the file into good rows and problems, with line numbers as in a spreadsheet.

    Empty lines and the template's example row are skipped without a warning.
    """

    places = {
        key: read.headers.index(header)
        for key, header in read.columns.items()
        if header
    }

    seen: set[str] = set()
    for line, cells in enumerate(reader, start=2):
        if line - 1 > MAX_ROWS:
            raise ValidationError(
                f"The file has more than {MAX_ROWS:,} rows. Split it and import "
                "each part."
            )

        values = {
            key: cells[place].strip() if place < len(cells) else ""
            for key, place in places.items()
        }
        if not any(cell.strip() for cell in cells) or values.get("name") == _EXAMPLE:
            continue

        phone = _phone(values["phone"], country)
        email = values.get("email", "")
        reason = ""

        if not phone:
            reason = "The phone number isn’t valid"
        elif phone in seen:
            reason = "This phone number is in the file twice"
        elif email and not _is_email(email):
            reason = "The email address isn’t valid"

        if reason:
            read.problems.append({"line": line, "reason": reason, "cells": cells})
            continue

        seen.add(phone)

        read.rows.append(
            _Row(
                line=line,
                phone=phone,
                name=values.get("name", "")[:200],
                email=email,
                customer_number=values.get("customer_number", "")[:200],
            )
        )


def _phone(value: str, country: str) -> str:
    # Spreadsheets drop the "+", or a leading 0.
    return normalise_phone(value, country or None) or (
        normalise_phone(f"+{value}") if value[:1].isdigit() else ""
    )


def _is_email(value: str) -> bool:
    try:
        validate_email(value)
    except InvalidValue:
        return False
    return len(value) <= 254


def _problem_file(read: _Read) -> str:
    """The rows that were left out, ready to correct and import again."""

    if not read.problems:
        return ""

    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow([*map(_safe, read.headers), "Problem"])
    width = len(read.headers)
    for problem in read.problems:
        cells = [*problem["cells"], *[""] * width][:width]
        writer.writerow([*map(_safe, cells), problem["reason"]])

    return out.getvalue()


def _safe(cell: str) -> str:
    """Spreadsheets run cells that start like a formula. Phone numbers are fine."""

    risky = cell[:1] in {"=", "@", "\t", "\r"} or (
        cell[:1] in {"+", "-"} and not cell[1:].replace(" ", "").isdigit()
    )
    return f"'{cell}" if risky else cell


# --- Saving --------------------------------------------------------------------


def _known(organisation_id, phones: list[str]) -> dict[str, Customer]:
    found = {}
    for start in range(0, len(phones), _BATCH):
        rows = CustomerIdentifier.objects.filter(
            organisation_id=organisation_id,
            identifier_type=CustomerIdentifier.Type.PHONE,
            normalized_value__in=phones[start : start + _BATCH],
        ).select_related("customer")
        found.update({row.normalized_value: row.customer for row in rows})

    return found


def _add(organisation_id, rows: list[_Row]) -> None:
    customers = Customer.objects.bulk_create(
        [
            Customer(
                organisation_id=organisation_id,
                display_name=row.name,
                email=row.email,
                external_reference=row.customer_number,
            )
            for row in rows
        ],
        batch_size=_BATCH,
    )
    CustomerIdentifier.objects.bulk_create(
        [
            CustomerIdentifier(
                organisation_id=organisation_id,
                customer=customer,
                identifier_type=CustomerIdentifier.Type.PHONE,
                normalized_value=row.phone,
            )
            for customer, row in zip(customers, rows, strict=True)
        ],
        batch_size=_BATCH,
    )


def _update(rows: list[_Row], known: dict[str, Customer]) -> None:
    # A customer with two numbers can be in the file twice: keep one object each.
    customers: dict = {}
    for row in rows:
        customer = customers.setdefault(known[row.phone].pk, known[row.phone])
        customer.display_name = row.name or customer.display_name
        customer.email = row.email or customer.email
        customer.external_reference = row.customer_number or customer.external_reference

    Customer.objects.bulk_update(
        customers.values(),
        ["display_name", "email", "external_reference"],
        batch_size=_BATCH,
    )

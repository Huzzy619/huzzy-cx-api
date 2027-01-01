"""The audience CSV template and the importer share one column definition."""

import csv
import io

import pytest

from apps.campaigns.services.audience import columns as audience_columns
from apps.campaigns.services.audience import csv_import as audience_import

pytestmark = pytest.mark.unit


def test_template_headers_are_exactly_the_importer_columns():
    rows = list(csv.reader(io.StringIO(audience_columns.template_csv())))
    assert rows[0] == list(audience_import.MAPPABLE)
    assert rows[0] == [column.key for column in audience_columns.COLUMNS]


def test_required_columns_are_the_ones_the_importer_requires():
    required = {c.key for c in audience_columns.COLUMNS if c.required}
    assert required == {"phone_number", "consent_ref"}


def test_template_example_row_is_marked_and_recognised():
    rows = list(csv.DictReader(io.StringIO(audience_columns.template_csv())))
    assert len(rows) == 1
    example = rows[0]
    assert example["consent_ref"] == audience_columns.EXAMPLE_MARKER
    assert audience_columns.is_example_row(example["consent_ref"])
    assert not audience_columns.is_example_row("REF-1")


def test_columns_body_lists_label_required_and_hint():
    body = audience_columns.columns_body()
    assert [item["key"] for item in body["columns"]] == list(audience_import.MAPPABLE)
    phone = body["columns"][0]
    assert phone["required"] is True and phone["label"] and phone["hint"]
    assert body["example_marker"] == audience_columns.EXAMPLE_MARKER

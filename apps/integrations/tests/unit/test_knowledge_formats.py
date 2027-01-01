"""Unit tests for the knowledge format allowlist."""

import pytest

from apps.integrations.services.knowledge import formats as knowledge_formats

pytestmark = pytest.mark.unit


def test_every_allowlisted_extension_resolves():
    for row in knowledge_formats.KNOWLEDGE_FORMATS:
        for ext in row.extensions:
            resolved = knowledge_formats.resolve_format(filename=f"sample{ext}")
            assert resolved.key == row.key


def test_mime_type_resolves_when_extension_missing():
    resolved = knowledge_formats.resolve_format(
        filename="upload",
        content_type="application/pdf",
    )
    assert resolved.key == "pdf"


def test_unknown_type_rejected():
    with pytest.raises(LookupError):
        knowledge_formats.resolve_format(
            filename="virus.exe", content_type="application/x-msdownload"
        )
    assert knowledge_formats.is_allowed(filename="notes.xyz") is False


def test_accept_attribute_includes_pdf_and_docx():
    accept = knowledge_formats.accept_attribute()
    assert ".pdf" in accept
    assert ".docx" in accept
    assert "application/pdf" in accept


def test_list_formats_shape():
    rows = knowledge_formats.list_formats()
    assert rows
    keys = {row["key"] for row in rows}
    assert {"pdf", "docx", "pptx", "html", "markdown", "image"}.issubset(keys)
    image = next(row for row in rows if row["key"] == "image")
    assert image["image"] is True

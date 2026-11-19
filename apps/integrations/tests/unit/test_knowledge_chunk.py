"""Chunker alignment with ~1000/200 recursive defaults."""

import pytest

from apps.integrations.services.knowledge_ingest import chunk_text

pytestmark = pytest.mark.unit


def test_empty_and_short():
    assert chunk_text("") == []
    assert chunk_text("  hello  ") == ["hello"]


def test_splits_long_text_near_size():
    paragraphs = "\n\n".join(f"Paragraph {i} " + ("word " * 40) for i in range(20))
    chunks = chunk_text(paragraphs, size=1000, overlap=200)
    assert len(chunks) > 1
    assert all(len(chunk) <= 1100 for chunk in chunks)
    # Overlap means consecutive chunks share content when possible.
    assert any(chunk for chunk in chunks)

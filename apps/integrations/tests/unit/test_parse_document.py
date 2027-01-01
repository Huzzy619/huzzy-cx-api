import pytest

from apps.common.exceptions import ValidationError
from apps.integrations.services.tools.transports import parse_document


def test_parse_document_rejects_empty():
    with pytest.raises(ValidationError, match="empty"):
        parse_document("")
    with pytest.raises(ValidationError, match="empty"):
        parse_document("   \n")


def test_parse_document_rejects_non_object_json():
    with pytest.raises(ValidationError, match="object"):
        parse_document("[]")


def test_parse_document_accepts_openapi_json():
    doc = parse_document(
        '{"openapi": "3.0.3", "info": {"title": "t", "version": "1"}, "paths": {}}'
    )
    assert doc["openapi"] == "3.0.3"


def test_parse_document_accepts_openapi_yaml():
    doc = parse_document(
        "openapi: '3.0.3'\ninfo:\n  title: t\n  version: '1'\npaths: {}\n"
    )
    assert doc["openapi"] == "3.0.3"

"""Correlation id is taken from the request or minted, then echoed."""

from __future__ import annotations

import pytest
from django.http import HttpResponse
from django.test import RequestFactory

from apps.common.middleware import CorrelationIdMiddleware, correlation_id_var

pytestmark = pytest.mark.unit


def _call(request):
    seen: dict[str, str] = {}

    def get_response(req):
        seen["id"] = req.correlation_id
        seen["var"] = correlation_id_var.get()
        return HttpResponse("ok")

    response = CorrelationIdMiddleware(get_response)(request)
    return response, seen


def test_missing_header_is_generated_and_echoed():
    response, seen = _call(RequestFactory().get("/"))
    assert seen["id"].startswith("corr_")
    assert len(seen["id"]) == len("corr_") + 32
    assert seen["var"] == seen["id"]
    assert response["X-Correlation-Id"] == seen["id"]
    assert correlation_id_var.get() == ""


def test_inbound_header_is_preserved():
    request = RequestFactory().get("/", HTTP_X_CORRELATION_ID="corr_inbound")
    response, seen = _call(request)
    assert seen["id"] == "corr_inbound"
    assert seen["var"] == "corr_inbound"
    assert response["X-Correlation-Id"] == "corr_inbound"

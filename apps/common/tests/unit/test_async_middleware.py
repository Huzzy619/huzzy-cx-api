"""Correlation and CORS middlewares run natively under ASGI."""

from __future__ import annotations

import pytest
from asgiref.sync import iscoroutinefunction
from django.http import HttpResponse
from django.test import AsyncRequestFactory, override_settings

from apps.common.middleware import (
    CorrelationIdMiddleware,
    CorsMiddleware,
    correlation_id_var,
)

pytestmark = pytest.mark.unit

ORIGIN = "https://console.kora.test"


def _async_view(seen: dict):
    async def get_response(request):
        seen["id"] = getattr(request, "correlation_id", None)
        seen["var"] = correlation_id_var.get()
        return HttpResponse("ok")

    return get_response


def test_middlewares_declare_async_capability():
    for middleware in (CorrelationIdMiddleware, CorsMiddleware):
        assert middleware.async_capable is True
        assert middleware.sync_capable is True


async def test_correlation_middleware_is_a_coroutine_in_async_chain():
    seen: dict = {}
    middleware = CorrelationIdMiddleware(_async_view(seen))
    assert iscoroutinefunction(middleware)

    response = await middleware(
        AsyncRequestFactory().get("/", headers={"X-Correlation-Id": "corr_async"})
    )

    assert seen == {"id": "corr_async", "var": "corr_async"}
    assert response["X-Correlation-Id"] == "corr_async"
    assert correlation_id_var.get() == ""


async def test_correlation_middleware_mints_an_id():
    seen: dict = {}
    response = await CorrelationIdMiddleware(_async_view(seen))(
        AsyncRequestFactory().get("/")
    )

    assert seen["id"].startswith("corr_")
    assert response["X-Correlation-Id"] == seen["id"]


@override_settings(CORS_ALLOWED_ORIGINS=[ORIGIN])
async def test_cors_preflight_is_answered_without_calling_the_view():
    seen: dict = {}
    middleware = CorsMiddleware(_async_view(seen))
    assert iscoroutinefunction(middleware)

    response = await middleware(
        AsyncRequestFactory().options(
            "/api/v1/auth/refresh",
            headers={"Origin": ORIGIN, "Access-Control-Request-Method": "POST"},
        )
    )

    assert seen == {}
    assert response.status_code == 204
    assert response["Access-Control-Allow-Origin"] == ORIGIN
    assert "POST" in response["Access-Control-Allow-Methods"]


@override_settings(CORS_ALLOWED_ORIGINS=[ORIGIN])
async def test_cors_decorates_allowed_origin_only():
    allowed = await CorsMiddleware(_async_view({}))(
        AsyncRequestFactory().get("/", headers={"Origin": ORIGIN})
    )
    denied = await CorsMiddleware(_async_view({}))(
        AsyncRequestFactory().get("/", headers={"Origin": "https://evil.test"})
    )

    assert allowed["Access-Control-Allow-Origin"] == ORIGIN
    assert allowed["Access-Control-Allow-Credentials"] == "true"
    assert "Access-Control-Allow-Origin" not in denied
    assert denied["Vary"] == "Origin"

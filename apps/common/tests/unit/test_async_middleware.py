"""The correlation-id middleware runs natively under ASGI."""

import pytest
from asgiref.sync import iscoroutinefunction
from django.http import HttpResponse
from django.test import AsyncRequestFactory

from apps.common.middleware import CorrelationIdMiddleware, correlation_id_var

pytestmark = pytest.mark.unit


def _async_view(seen: dict):
    async def get_response(request):
        seen["id"] = getattr(request, "correlation_id", None)
        seen["var"] = correlation_id_var.get()
        return HttpResponse("ok")

    return get_response


def test_middleware_declares_async_capability():
    assert CorrelationIdMiddleware.async_capable is True
    assert CorrelationIdMiddleware.sync_capable is True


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

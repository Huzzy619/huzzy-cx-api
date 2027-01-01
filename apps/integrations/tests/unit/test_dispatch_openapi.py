"""How call_openapi places tool parameters on the outgoing request."""

import json

import httpx
import pytest
import respx

from apps.common.exceptions import ValidationError
from apps.integrations.models import IntegrationSource, ToolDefinition
from apps.integrations.services.tools.transports import call_openapi

BASE = "http://mockoon:3001/food"


def _source() -> IntegrationSource:
    return IntegrationSource(
        base_url=BASE,
        auth_type=IntegrationSource.AuthType.NONE,
        timeout_seconds=2,
    )


def _tool(method: str, path: str) -> ToolDefinition:
    return ToolDefinition(name="t", http_method=method, http_path=path)


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH"])
async def test_write_methods_send_non_path_parameters_as_json_body(method):
    with respx.mock:
        route = respx.route(method=method, url=f"{BASE}/v1/orders/ord_1").mock(
            return_value=httpx.Response(201, json={"ok": True})
        )
        status, body = await call_openapi(
            _source(),
            _tool(method, "/v1/orders/{order_id}"),
            {
                "order_id": "ord_1",
                "items": [{"sku": "jollof", "qty": 2}],
                "note": "hot",
            },
        )

    assert status == 201
    assert body == {"ok": True}
    request = route.calls.last.request
    assert request.url.query == b""
    assert json.loads(request.content) == {
        "items": [{"sku": "jollof", "qty": 2}],
        "note": "hot",
    }


async def test_get_sends_non_path_parameters_as_query_and_no_body():
    with respx.mock:
        route = respx.get(f"{BASE}/v1/menu").mock(
            return_value=httpx.Response(200, json=[{"sku": "jollof"}])
        )
        status, body = await call_openapi(
            _source(), _tool("GET", "/v1/menu"), {"q": "rice", "limit": 3}
        )

    assert status == 200
    assert body == {"result": [{"sku": "jollof"}]}
    request = route.calls.last.request
    assert dict(request.url.params) == {"q": "rice", "limit": "3"}
    assert request.content == b""


async def test_post_without_extra_parameters_sends_no_body():
    with respx.mock:
        route = respx.post(f"{BASE}/v1/orders/ord_1/cancel").mock(
            return_value=httpx.Response(200, json={"status": "cancelled"})
        )
        await call_openapi(
            _source(),
            _tool("POST", "/v1/orders/{order_id}/cancel"),
            {"order_id": "ord_1"},
        )

    assert route.calls.last.request.content == b""


async def test_nested_url_values_in_a_body_are_rejected():
    with pytest.raises(ValidationError):
        await call_openapi(
            _source(),
            _tool("POST", "/v1/orders"),
            {"items": [{"callback": "https://evil.example/x"}]},
        )

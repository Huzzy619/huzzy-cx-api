"""Slow external calls hand the pooled database connection back first."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import pytest
import respx
from django.test import override_settings

from apps.ai_core import decisions
from apps.integrations.models import IntegrationSource
from apps.integrations.services.tools import transports as dispatch

pytestmark = pytest.mark.unit

APPS = Path(__file__).resolve().parents[2]

# Slow waits that do not construct an httpx client in the same module.
OTHER_SLOW_MODULES = (
    "actions/services/starter.py",
    "ai_core/decisions.py",
    "ai_core/postcall_summary.py",
    "developer/services/dispatch.py",
    "developer/services/webhooks.py",
    "interactions/services/transcripts/artifacts.py",
    "interactions/services/temporal_bridge.py",
    "interactions/services/postcall/starter.py",
    "messaging/services/attachments/media.py",
    "messaging/services/conversation/starter.py",
    "notifications/messaging/email/handlers/smtp_sender.py",
    "notifications/services/delivery/starter.py",
    "telephony/services/livekit/control.py",
    "voice_agents/services/testing/chat_test.py",
    "voice_agents/services/studio/refine.py",
    "workflows/services/execution/starter.py",
)


def _modules_that_open_an_http_client() -> list[str]:
    found = []
    for path in APPS.rglob("*.py"):
        if "tests" in path.parts or "migrations" in path.parts:
            continue
        if path.name == "egress.py":
            continue  # Builds the guarded client; its callers do the waiting.

        source = path.read_text(encoding="utf-8")
        if "httpx.AsyncClient(" in source or "guarded_client(" in source:
            found.append(str(path.relative_to(APPS)))

    return sorted(found)


@pytest.mark.parametrize(
    "module",
    sorted({*_modules_that_open_an_http_client(), *OTHER_SLOW_MODULES}),
)
def test_module_with_a_slow_call_releases_the_connection(module):
    source = (APPS / module).read_text(encoding="utf-8")
    assert "await release_db_connection()" in source


@respx.mock
async def test_tool_call_releases_before_the_tenant_api_is_called():
    order: list[str] = []
    respx.get("https://tenant.example.com/orders").mock(
        side_effect=lambda request: order.append("send") or httpx.Response(200, json={})
    )

    source = SimpleNamespace(
        base_url="https://tenant.example.com",
        auth_type=IntegrationSource.AuthType.NONE,
        timeout_seconds=5,
    )

    tool = SimpleNamespace(http_path="/orders", http_method="GET")

    with (
        patch.object(dispatch, "assert_egress_allowed", AsyncMock()),
        patch.object(dispatch, "assert_same_host", AsyncMock()),
        patch.object(
            dispatch,
            "release_db_connection",
            AsyncMock(side_effect=lambda: order.append("release")),
        ),
    ):
        await dispatch.call_openapi(source, tool, {})

    assert order == ["release", "send"]


@override_settings(JEV_ENABLED=True, TYPESAFE_API_KEY="test-key")
async def test_jev_decision_releases_before_the_model_is_called():
    order: list[str] = []

    class FakeJev:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def system_one(self, **kwargs):
            order.append("send")
            return SimpleNamespace(answers={})

    with (
        patch.object(decisions, "get_jev_client", FakeJev),
        patch.object(
            decisions,
            "release_db_connection",
            AsyncMock(side_effect=lambda: order.append("release")),
        ),
    ):
        _, source = await decisions.run_jev_decision(
            state={}, questions={}, log_label="test"
        )

    assert source == "ok"
    assert order == ["release", "send"]

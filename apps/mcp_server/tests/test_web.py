"""The sign-in pages and server set-up, over HTTP without a network."""

import httpx
import pytest
from django.core.exceptions import ImproperlyConfigured
from key_value.aio.stores.memory import MemoryStore

from apps.identity.services.sign_in import throttle
from apps.mcp_server.auth import sign_in
from apps.mcp_server.server import build_server
from apps.mcp_server.web import KoraPages, LimitRegistration

RETURN_TO = "http://localhost:5555/callback"


@pytest.fixture(autouse=True)
def mcp_settings(settings):
    settings.MCP_CLIENT_SECRET = "c" * 40
    settings.MCP_SIGNING_KEY = "s" * 40
    settings.MCP_STORAGE_KEY = "k" * 40
    settings.MCP_PUBLIC_URL = "https://mcp.test"
    settings.FRONTEND_URL = "https://kora.test"


def browser():
    app = LimitRegistration(
        KoraPages(
            build_server(sign_in(MemoryStore())).http_app(
                path="/mcp", stateless_http=True
            )
        )
    )
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="https://mcp.test",
        follow_redirects=True,
    )


async def test_the_consent_page_is_koras_and_names_the_app():
    async with browser() as http:
        client = await http.post(
            "/register",
            json={"client_name": "Claude <b>", "redirect_uris": [RETURN_TO]},
        )
        page = await http.get(
            "/authorize",
            params={
                "response_type": "code",
                "client_id": client.json()["client_id"],
                "redirect_uri": RETURN_TO,
                "code_challenge": "x" * 43,
                "code_challenge_method": "S256",
                "state": "s",
            },
        )

    assert page.status_code == 200
    assert "Claude &lt;b&gt;" in page.text and RETURN_TO in page.text
    assert "Connect an app to Kora" in page.text
    assert "Only continue if you started this" in page.text
    assert "fastmcp" not in page.text.lower()
    assert page.headers["x-frame-options"] == "DENY"
    assert int(page.headers["content-length"]) == len(page.content)


async def test_nothing_answers_without_signing_in():
    async with browser() as http:
        assert (await http.post("/mcp", json={})).status_code == 401
        assert (await http.get("/healthz")).text == "ok"


@pytest.mark.parametrize(
    "name", ["MCP_CLIENT_SECRET", "MCP_SIGNING_KEY", "MCP_STORAGE_KEY"]
)
def test_the_server_will_not_start_with_a_weak_secret(settings, name):
    setattr(settings, name, "short")
    with pytest.raises(ImproperlyConfigured, match=name):
        sign_in(MemoryStore())


async def test_an_oversized_registration_is_refused_before_it_is_stored():
    async with browser() as client:
        response = await client.post(
            "/register",
            json={
                "client_name": "x" * 100_000,
                "redirect_uris": ["http://localhost:5000/callback"],
            },
        )

    assert response.status_code == 413


async def test_one_address_cannot_register_apps_without_end(monkeypatch):
    monkeypatch.setattr("apps.mcp_server.web.REGISTRATIONS_A_MINUTE", 2)
    await throttle.reset("mcp-register:127.0.0.1")
    app = {"client_name": "App", "redirect_uris": ["http://localhost:5000/callback"]}

    async with browser() as client:
        codes = [
            (await client.post("/register", json=app)).status_code for _ in range(3)
        ]

    assert codes == [201, 201, 429]

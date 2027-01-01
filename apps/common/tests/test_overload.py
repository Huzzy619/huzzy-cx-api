"""A process with too many requests waiting refuses new ones, not everyone."""

import asyncio

import pytest
from django.db import OperationalError
from psycopg_pool import PoolTimeout

from apps.common.overload import OverloadGuard
from config.api import _database_error_handler

pytestmark = pytest.mark.unit


class Server:
    """The guard around an app that answers once ``release`` is set."""

    def __init__(self):
        self.release = asyncio.Event()
        self.finish = asyncio.Event()
        self.guard = OverloadGuard(self._app)

    async def _app(self, scope, receive, send):
        await self.release.wait()
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await self.finish.wait()

    async def ask(self, path="/api/v1/org/customers", method="GET", origin=""):
        """The first message sent back: the status and headers."""

        sent = asyncio.Queue()

        scope = {
            "type": "http",
            "method": method,
            "path": path,
            "headers": [(b"origin", origin.encode())] if origin else [],
        }

        running = asyncio.create_task(self.guard(scope, None, sent.put))
        self.tasks = [*getattr(self, "tasks", []), running]
        start = await sent.get()

        return start["status"], dict(start["headers"])


@pytest.fixture
def server(settings):
    settings.MAX_WAITING_REQUESTS = 2
    return Server()


async def test_new_requests_are_refused_only_while_too_many_wait(server):
    waiting = [asyncio.create_task(server.ask()) for _ in range(2)]
    await asyncio.sleep(0.01)

    status, headers = await server.ask()
    assert status == 503
    assert headers[b"retry-after"] == b"2"

    server.release.set()
    assert [status for status, _ in await asyncio.gather(*waiting)] == [200, 200]
    # Those two are still sending their answers, which holds nobody up.
    assert server.guard.waiting == 0
    assert (await server.ask())[0] == 200
    server.finish.set()
    await asyncio.gather(*server.tasks)
    assert server.guard.waiting == 0


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/healthz"),
        ("POST", "/api/v1/auth/refresh"),
        ("POST", "/api/v1/webhooks/whatsapp/1"),
        ("POST", "/api/v1/internal/voice/credentials"),
        ("POST", "/api/v1/org/internal/voice/tools/run"),
        ("OPTIONS", "/api/v1/org/customers"),
    ],
)
async def test_calls_that_must_not_fail_are_always_answered(server, method, path):
    server.guard.waiting = 50
    server.release.set()
    server.finish.set()
    assert (await server.ask(path, method))[0] == 200


async def test_the_console_can_read_the_refusal(server, settings):
    settings.CORS_ALLOWED_ORIGINS = ["https://console.test"]
    server.guard.waiting = 2
    _, headers = await server.ask(origin="https://console.test")
    assert headers[b"access-control-allow-origin"] == b"https://console.test"
    _, headers = await server.ask(origin="https://elsewhere.test")
    assert b"access-control-allow-origin" not in headers


def test_no_free_database_connection_is_a_503():
    error = OperationalError("couldn't get a connection")
    error.__cause__ = PoolTimeout("couldn't get a connection")
    assert _database_error_handler(None, error).status_code == 503

    with pytest.raises(OperationalError):
        _database_error_handler(None, OperationalError("the database is gone"))

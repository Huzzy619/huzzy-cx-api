"""Requests to addresses customers give us never reach a private network."""

import httpcore
import pytest

from apps.common.exceptions import ValidationError
from apps.integrations.services.security import egress

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "host",
    [
        "100.64.0.1",
        "100.127.255.254",
        "[::ffff:10.0.0.5]",
        "[::ffff:127.0.0.1]",
        "[64:ff9b::a00:5]",
        "[fd00::1]",
        "0.0.0.0",
    ],
)
async def test_unusual_private_addresses_are_refused(host):
    with pytest.raises(ValidationError):
        await egress.assert_egress_allowed(f"https://{host}/x")


def _resolves_to(monkeypatch, *answers):
    """Each lookup gives the next answer, like a name whose owner changes it."""

    replies = iter(answers)

    async def resolve(host, port):
        return [next(replies)]

    monkeypatch.setattr(egress, "_resolve", resolve)


@pytest.fixture
def connections(monkeypatch):
    made = []

    async def connect_tcp(self, host, port, *args, **kwargs):  # noqa: ARG001
        made.append((host, port))
        raise httpcore.ConnectError("nothing listens in tests")

    monkeypatch.setattr(httpcore.AnyIOBackend, "connect_tcp", connect_tcp)

    return made


async def test_a_name_that_turns_private_after_the_check_is_refused(
    monkeypatch, connections
):
    _resolves_to(monkeypatch, "93.184.216.34", "127.0.0.1")
    await egress.assert_egress_allowed("https://rebind.example/x")

    async with egress.guarded_client() as client:
        with pytest.raises(ValidationError):
            await client.get("https://rebind.example/x")

    assert connections == []


async def test_the_connection_goes_to_the_address_that_was_checked(
    monkeypatch, connections
):
    _resolves_to(monkeypatch, "93.184.216.34")

    async with egress.guarded_client() as client:
        with pytest.raises(egress.httpx.ConnectError):
            await client.get("https://public.example/x")

    assert connections == [("93.184.216.34", 443)]

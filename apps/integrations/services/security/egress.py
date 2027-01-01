"""Which addresses we may call when a customer gives us the address.

``assert_egress_allowed`` gives an early, clear refusal. ``guarded_client``
checks again at the moment of connecting, because a name can point somewhere
else by then. Use both for any address that comes from outside.
"""

import asyncio
import ipaddress
import socket
from collections.abc import Iterable
from typing import Any
from urllib.parse import urlparse

import httpcore
import httpx

from apps.common.exceptions import ValidationError

_BLOCKED_HOSTS = frozenset(
    {
        "localhost",
        "metadata.google.internal",
        "169.254.169.254",
    }
)
_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_MOCKOON_HOST = "mockoon"
_MOCKOON_PORT = 3001


async def assert_egress_allowed(url: str) -> None:
    """Reject loopback, link-local, private, and metadata destinations.

    The only plaintext exception is the Compose Mockoon host.
    """

    parsed = urlparse(url)
    host = (parsed.hostname or "").lower().rstrip(".")
    if not host or not parsed.scheme:
        raise ValidationError("Destination is not allowed.")
    if host in _BLOCKED_HOSTS or host.endswith(".localhost"):
        raise ValidationError("Destination is not allowed.")

    if parsed.scheme == "http":
        port = parsed.port or 80
        if host == _MOCKOON_HOST and port == _MOCKOON_PORT:
            return

        raise ValidationError("Destination is not allowed.")

    if parsed.scheme != "https":
        raise ValidationError("Destination is not allowed.")

    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None

    if literal is not None:
        _reject_ip(literal)
        return

    try:
        addresses = await _resolve(host, parsed.port or 443)
    except socket.gaierror as exc:
        raise ValidationError("Destination is not allowed.") from exc

    _reject_private(addresses)


async def assert_same_host(left: str, right: str) -> None:
    """Both URLs must already be allowed and must name the same host."""

    await assert_egress_allowed(left)
    await assert_egress_allowed(right)

    if urlparse(left).hostname != urlparse(right).hostname:
        raise ValidationError("Destination host does not match the source.")


def guarded_client(**options: Any) -> httpx.AsyncClient:
    """An HTTP client that cannot connect to a private address."""

    return httpx.AsyncClient(transport=_GuardedTransport(), **options)


class _GuardedTransport(httpx.AsyncHTTPTransport):
    def __init__(self) -> None:
        super().__init__()
        self._pool = httpcore.AsyncConnectionPool(
            ssl_context=httpx.create_ssl_context(),
            network_backend=_GuardedBackend(),
        )


class _GuardedBackend(httpcore.AsyncNetworkBackend):
    """Looks the name up once, checks it, and connects to that very address."""

    def __init__(self) -> None:
        # ``Any``: httpcore falls back to a stub class when anyio is not installed.
        self._network: Any = httpcore.AnyIOBackend()

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        if (host, port) == (_MOCKOON_HOST, _MOCKOON_PORT):
            addresses = [host]
        else:
            try:
                addresses = await _resolve(host, port)
            except socket.gaierror as exc:
                raise httpcore.ConnectError(str(exc)) from exc
            _reject_private(addresses)

        failure: Exception = httpcore.ConnectError("The name has no address.")
        for address in addresses:
            try:
                return await self._network.connect_tcp(
                    address, port, timeout, local_address, socket_options
                )
            except (httpcore.ConnectError, httpcore.ConnectTimeout) as exc:
                failure = exc

        raise failure

    async def sleep(self, seconds: float) -> None:
        await self._network.sleep(seconds)


async def _resolve(host: str, port: int) -> list[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(
        host, port, type=socket.SOCK_STREAM
    )
    return list(dict.fromkeys(str(info[4][0]) for info in infos))


def _reject_private(addresses: list[str]) -> None:
    if not addresses:
        raise ValidationError("Destination is not allowed.")
    for address in addresses:
        _reject_ip(ipaddress.ip_address(address))


def _reject_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> None:
    if isinstance(ip, ipaddress.IPv6Address):
        # An IPv4 address can be written inside an IPv6 one.
        if ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        elif ip in _NAT64:
            ip = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)

    if (
        # Also covers carrier-grade NAT (100.64.0.0/10), which is not "private".
        not ip.is_global
        or ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    ):
        raise ValidationError("Destination is not allowed.")

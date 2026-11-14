"""Outbound host allowlist for tenant HTTP and MCP calls."""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from urllib.parse import urlparse

from apps.common.exceptions import ValidationError

_BLOCKED_HOSTS = frozenset(
    {
        "localhost",
        "metadata.google.internal",
        "169.254.169.254",
    }
)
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
        loop = asyncio.get_running_loop()
        infos = await loop.getaddrinfo(host, parsed.port or 443)
    except socket.gaierror as exc:
        raise ValidationError("Destination is not allowed.") from exc
    if not infos:
        raise ValidationError("Destination is not allowed.")
    for info in infos:
        _reject_ip(ipaddress.ip_address(info[4][0]))


async def assert_same_host(left: str, right: str) -> None:
    """Both URLs must already be allowed and must name the same host."""

    await assert_egress_allowed(left)
    await assert_egress_allowed(right)
    if urlparse(left).hostname != urlparse(right).hostname:
        raise ValidationError("Destination host does not match the source.")


def _reject_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> None:
    if (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    ):
        raise ValidationError("Destination is not allowed.")

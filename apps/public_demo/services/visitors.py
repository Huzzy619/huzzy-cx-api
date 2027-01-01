"""Tell visitors apart for the limits, without keeping their address."""

import hashlib
import hmac
from ipaddress import IPv6Address, ip_address, ip_network

from django.conf import settings


def visitor_hash(ip: str | None) -> str:
    """The same visitor gives the same value; the address can't be read back.

    Callers with no known address share one value, and so one limit.
    """

    return _keyed_hash("visitor", _household(ip))


def token_hash(token: str) -> str:
    return _keyed_hash("end-token", token)


def _household(ip: str | None) -> str:
    """One IPv6 connection owns a whole /64, so addresses in it count as one."""

    try:
        address = ip_address(ip or "")
    except ValueError:
        return "unknown"

    if isinstance(address, IPv6Address):
        if address.ipv4_mapped:
            return str(address.ipv4_mapped)
        return str(ip_network(f"{address}/64", strict=False))

    return str(address)


def _keyed_hash(purpose: str, value: str) -> str:
    key = f"public-demo:{purpose}:{settings.SECRET_KEY}".encode()
    return hmac.new(key, value.encode(), hashlib.sha256).hexdigest()

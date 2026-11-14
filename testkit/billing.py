"""Test doubles for the async billing clients."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

from apps.billing.payment_gateways.base import VerifiedTransaction


def fake_lago_client(**returns) -> AsyncMock:
    """An ``async with``-able ``LagoClient`` double.

    Patch the class to return it, e.g.
    ``patch("apps.billing.services.usage.LagoClient", return_value=client)``.
    Keyword arguments set the return value of the named client methods.
    """

    client = AsyncMock()
    client.__aenter__.return_value = client
    client.__aexit__.return_value = False
    for method, value in returns.items():
        getattr(client, method).return_value = value
    return client


def fake_gateway(verified: VerifiedTransaction) -> MagicMock:
    gateway = MagicMock()
    gateway.verify_transaction = AsyncMock(return_value=verified)
    return gateway

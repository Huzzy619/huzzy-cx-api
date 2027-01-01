import pytest

from apps.integrations.services.security import egress


@pytest.fixture(autouse=True)
def _no_dns_lookups(monkeypatch):
    """Made-up hosts such as chat.example count as public ones."""

    async def resolve(host, port):  # noqa: ARG001
        return ["93.184.216.34"]

    monkeypatch.setattr(egress, "_resolve", resolve)

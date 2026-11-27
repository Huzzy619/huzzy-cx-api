"""Without a ledger URL nothing is sent and nothing is reported as done."""

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from apps.actions.models import ExecutionAttempt
from apps.actions.services import ledger


@pytest.fixture(autouse=True)
def _no_ledger(settings):
    settings.HRA_LEDGER_BASE_URL = ""
    settings.HRA_RECONCILE_URL = ""


@pytest.fixture
def no_network():
    with patch.object(
        ledger.httpx, "AsyncClient", side_effect=AssertionError("sent a request")
    ):
        yield


async def test_posting_without_a_ledger_fails_without_sending(no_network, caplog):
    request = SimpleNamespace(id="r1", amount=10, currency="NGN", payload={})

    outcome, status = await ledger._post(request, "key-1")

    assert (outcome, status) == (ExecutionAttempt.Outcome.FAILED, None)
    assert "HRA_LEDGER_BASE_URL" in caplog.text


async def test_reconciling_without_a_ledger_stays_unknown(no_network):
    assert await ledger._read("key-1") == ("UNKNOWN", ExecutionAttempt.Outcome.UNKNOWN)


def test_the_defaults_point_nowhere():
    from pathlib import Path

    source = Path(ledger.__file__).read_text()
    assert "mockoon" not in source

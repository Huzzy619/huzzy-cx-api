"""retry_on_connection_error retries sync and async callables."""

from __future__ import annotations

import pytest
from django.db import OperationalError

from apps.common import base_repository
from apps.common.base_repository import retry_on_connection_error

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _no_backoff(monkeypatch):
    monkeypatch.setattr(base_repository, "_RETRY_BACKOFF_SECONDS", (0, 0))


def _flaky(failures: int):
    calls = {"n": 0}

    def step():
        calls["n"] += 1
        if calls["n"] <= failures:
            raise OperationalError("connection reset")
        return "ok"

    return calls, step


async def test_async_method_is_awaited_and_retried():
    calls, step = _flaky(2)

    @retry_on_connection_error()
    async def query():
        return step()

    assert await query() == "ok"
    assert calls["n"] == 3


async def test_async_method_gives_up_after_three_attempts():
    calls, step = _flaky(5)

    @retry_on_connection_error()
    async def query():
        return step()

    with pytest.raises(OperationalError):
        await query()
    assert calls["n"] == 3


def test_sync_method_is_retried():
    calls, step = _flaky(1)

    @retry_on_connection_error()
    def query():
        return step()

    assert query() == "ok"
    assert calls["n"] == 2


async def test_other_errors_are_not_retried():
    calls = {"n": 0}

    @retry_on_connection_error()
    async def query():
        calls["n"] += 1
        raise ValueError("bad input")

    with pytest.raises(ValueError):
        await query()
    assert calls["n"] == 1

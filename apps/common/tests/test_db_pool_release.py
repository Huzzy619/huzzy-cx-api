"""A request must hand its pooled connection back before a slow external call."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import pytest
from asgiref.sync import ThreadSensitiveContext, async_to_sync, sync_to_async
from django.db import OperationalError, connection, transaction

from apps.common.db import release_db_connection

pytestmark = [pytest.mark.integration, pytest.mark.django_db(transaction=True)]


@pytest.fixture
def one_connection_pool():
    """A real pool with a single slot and a short wait, then the old settings."""

    saved = {
        key: connection.settings_dict.get(key)
        for key in ("OPTIONS", "CONN_MAX_AGE", "CONN_HEALTH_CHECKS")
    }
    connection.close()
    connection.settings_dict["OPTIONS"] = {
        **saved["OPTIONS"],
        "pool": {"min_size": 1, "max_size": 1, "timeout": 0.5},
    }
    connection.settings_dict["CONN_MAX_AGE"] = 0

    try:
        yield
    finally:
        connection.close()
        connection.close_pool()
        connection.settings_dict.update(saved)


def _query() -> int:
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1")
        return cursor.fetchone()[0]


def _finish_request() -> None:
    # Stands in for request_finished. A function, so that ``connection`` is
    # looked up on the request's own thread.
    connection.close()


async def _request(*, release: bool) -> int:
    """One ASGI-like request: query, wait on something slow, query again."""

    async with ThreadSensitiveContext():
        try:
            await sync_to_async(_query)()

            if release:
                await release_db_connection()

            await asyncio.sleep(1)
            return await sync_to_async(_query)()
        finally:
            await sync_to_async(_finish_request)()


async def _two_requests(*, release: bool) -> list:
    async def second():
        await asyncio.sleep(0.2)
        return await _request(release=release)

    return await asyncio.gather(
        _request(release=release), second(), return_exceptions=True
    )


def _serve(*, release: bool) -> list:
    """Run both requests on a fresh thread.

    A server's request starts with no connection object. The test thread has
    one, and ``asyncio.run`` here would carry it into both requests.
    """

    with ThreadPoolExecutor(max_workers=1) as server:
        return server.submit(asyncio.run, _two_requests(release=release)).result()


def test_released_connections_let_slow_requests_share_one_slot(one_connection_pool):
    assert _serve(release=True) == [1, 1]


def test_without_a_release_the_second_request_cannot_get_a_connection(
    one_connection_pool,
):
    first, second = _serve(release=False)
    assert first == 1
    assert isinstance(second, OperationalError)


def test_release_inside_a_transaction_keeps_the_connection(one_connection_pool):
    with transaction.atomic():
        _query()
        held = connection.connection
        # async_to_sync runs the release on this thread, which owns the
        # transaction.
        async_to_sync(release_db_connection)()
        assert connection.connection is held


def test_release_without_a_pool_keeps_the_connection():
    _query()
    held = connection.connection

    with patch.object(connection, "close") as close:
        async_to_sync(release_db_connection)()

    close.assert_not_called()
    assert connection.connection is held

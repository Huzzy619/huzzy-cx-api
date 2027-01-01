"""A pooled connection must go back to the pool even if its thread dies holding it.

Django keeps one DatabaseWrapper per thread or async context. When a request's
worker thread exits before Django closes the connection (a cancelled request whose
cleanup could not run, for example), the wrapper is garbage-collected, psycopg
closes the socket, and psycopg_pool still counts the connection as lent. Ten of
those and the pool is full for ever: every request fails with PoolTimeout.
"""

import gc
import threading

import pytest
from django.db import connections

from config.db_pool import apply_db_pool

pytestmark = pytest.mark.integration


def _pooled_wrapper_class_and_settings():
    settings = {**connections["default"].settings_dict}
    settings["OPTIONS"] = {
        k: v for k, v in settings.get("OPTIONS", {}).items() if k != "pool"
    }
    apply_db_pool(settings, max_size=1, min_size=1, timeout=2)
    backend = __import__(settings["ENGINE"] + ".base", fromlist=["DatabaseWrapper"])

    return backend.DatabaseWrapper, settings


@pytest.mark.django_db(transaction=True)
def test_connection_lost_with_its_thread_returns_to_the_pool():
    wrapper_class, settings = _pooled_wrapper_class_and_settings()
    alias = "default"  # contrib.postgres caches type OIDs per alias
    # The pool's configure callback is bound to the wrapper that creates it, so
    # create it up front, as the server does on its first request.
    owner = wrapper_class(settings, alias)
    assert owner.pool is not None

    def use_and_abandon():
        wrapper = wrapper_class(settings, alias)
        with wrapper.cursor() as cursor:
            cursor.execute("SELECT 1")
        # The thread ends without wrapper.close(): the connection is abandoned.

    worker = threading.Thread(target=use_and_abandon)
    worker.start()
    worker.join()
    gc.collect()

    probe = wrapper_class(settings, alias)

    try:
        with probe.cursor() as cursor:  # times out after 2s if the pool leaked
            cursor.execute("SELECT 1")
            assert cursor.fetchone() == (1,)
    finally:
        probe.close()
        owner.close_pool()


@pytest.mark.django_db(transaction=True)
def test_normal_close_returns_the_connection_once():
    wrapper_class, settings = _pooled_wrapper_class_and_settings()
    alias = "default"
    first = wrapper_class(settings, alias)
    with first.cursor() as cursor:
        cursor.execute("SELECT 1")

    first.close()
    del first
    gc.collect()

    second = wrapper_class(settings, alias)

    try:
        with second.cursor() as cursor:
            cursor.execute("SELECT 1")

        stats = second.pool.get_stats()
        assert stats.get("pool_size", 1) <= 1
        assert stats.get("returns_bad", 0) == 0
    finally:
        second.close()
        second.close_pool()

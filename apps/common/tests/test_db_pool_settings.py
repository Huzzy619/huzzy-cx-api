"""The connection pool is opt-in per process through DB_POOL_MAX_SIZE."""

import pytest

from config.db_pool import apply_db_pool

pytestmark = pytest.mark.unit


def test_zero_max_size_leaves_the_database_settings_alone():
    db = {"ENGINE": "django.db.backends.postgresql", "CONN_MAX_AGE": 60}
    apply_db_pool(db, max_size=0, min_size=2, timeout=10)
    assert db == {"ENGINE": "django.db.backends.postgresql", "CONN_MAX_AGE": 60}


def test_pool_disables_persistent_connections_and_keeps_other_options():
    db = {"CONN_MAX_AGE": 60, "OPTIONS": {"sslmode": "require"}}
    apply_db_pool(db, max_size=10, min_size=2, timeout=10)
    assert db["CONN_MAX_AGE"] == 0
    assert db["CONN_HEALTH_CHECKS"] is True
    assert db["OPTIONS"] == {
        "sslmode": "require",
        "pool": {"min_size": 2, "max_size": 10, "timeout": 10},
    }


def test_min_size_never_exceeds_max_size():
    db: dict = {}
    apply_db_pool(db, max_size=1, min_size=2, timeout=10)
    assert db["OPTIONS"]["pool"]["min_size"] == 1

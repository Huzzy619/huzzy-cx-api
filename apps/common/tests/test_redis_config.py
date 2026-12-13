"""Each Redis job can move to its own (managed, TLS) instance by env alone."""

import ssl

import pytest

from config.redis import celery_redis_ssl, redis_url

pytestmark = pytest.mark.unit


def test_every_job_falls_back_to_redis_url(settings):
    settings.REDIS_URL = "redis://shared:6379/0"
    settings.REDIS_CACHE_URL = ""
    settings.REDIS_STATE_URL = ""
    assert redis_url("cache") == "redis://shared:6379/0"
    assert redis_url("state") == "redis://shared:6379/0"


def test_a_job_specific_url_wins(settings):
    settings.REDIS_URL = "redis://shared:6379/0"
    settings.REDIS_STATE_URL = "rediss://state.example:6380/0"
    assert redis_url("state") == "rediss://state.example:6380/0"


def test_celery_tls_only_for_rediss_without_cert_option():
    assert celery_redis_ssl("redis://r:6379/1") is None
    assert celery_redis_ssl("amqp://guest@rabbit//") is None
    assert celery_redis_ssl("rediss://r:6380/1?ssl_cert_reqs=required") is None
    assert celery_redis_ssl("rediss://r:6380/1") == {"ssl_cert_reqs": ssl.CERT_REQUIRED}

"""Session-scoped Postgres + Redis testcontainers (Murya-style)."""

from __future__ import annotations

import os

import structlog
from django.conf import settings
from testcontainers.postgres import PostgresContainer
from testcontainers.redis import RedisContainer

logger = structlog.get_logger(__name__)

containers: dict = {}


def start_postgres():
    postgres = PostgresContainer(
        image="postgres:16.4",
        username="postgres",
        password="password",
        dbname="test",
        driver="psycopg",
    )
    postgres.start()

    settings.DATABASES["default"]["HOST"] = postgres.get_container_host_ip()
    settings.DATABASES["default"]["PORT"] = postgres.get_exposed_port(5432)
    settings.DATABASES["default"]["NAME"] = "test"
    settings.DATABASES["default"]["USER"] = "postgres"
    settings.DATABASES["default"]["PASSWORD"] = "password"
    settings.DATABASES["default"]["ENGINE"] = "django.db.backends.postgresql"

    return postgres


def start_redis():
    redis_container = RedisContainer(image="redis/redis-stack:latest")
    redis_container.start()

    redis_url = (
        f"redis://{redis_container.get_container_host_ip()}"
        f":{redis_container.get_exposed_port(6379)}"
    )
    # Keep LocMemCache from test settings for speed; expose REDIS_URL for Celery.
    settings.REDIS_URL = redis_url
    return redis_container


def stop_container(container, name: str) -> None:
    if container:
        logger.info("stopping_test_container", name=name)
        container.stop()


def pytest_configure(config):  # noqa: ARG001
    logger.info("starting_test_containers")
    containers["postgres"] = start_postgres()
    containers["redis"] = start_redis()

    redis = containers["redis"]
    redis_url = (
        f"redis://{redis.get_container_host_ip()}:{redis.get_exposed_port(6379)}"
    )
    os.environ.update(
        {
            "REDIS_URL": redis_url,
            "CELERY_BROKER_URL": redis_url,
            "CELERY_RESULT_BACKEND": redis_url,
        }
    )
    settings.CELERY_BROKER_URL = redis_url
    settings.CELERY_RESULT_BACKEND = redis_url
    logger.info("test_containers_ready")


def pytest_sessionfinish(session, exitstatus):  # noqa: ARG001
    logger.info("stopping_test_containers")
    stop_container(containers.get("postgres"), "postgres")
    stop_container(containers.get("redis"), "redis")

"""Production refuses to start on a secret anybody can read in our code."""

import os
import subprocess
import sys

import pytest
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

from apps.common.secret_checks import require_strong_secret

pytestmark = pytest.mark.security

STRONG = "Zk7f2q9Xw4Lr8Tn1Vb6Yc3Hd5Jg0MsPa"


@pytest.mark.parametrize(
    "value",
    [
        "",
        "short-secret",
        "dev-voice-worker-token",
        "dev-auth-jwt-secret-change-me-32b",
        "change-me-auth-jwt-secret-at-least-32b",
        "REPLACE_ME_MIN_32_CHARS_xxxxxxxxxxxx",
        "replace-with-at-least-32-byte-secret",
        "a" * 48,
    ],
)
def test_a_weak_or_published_secret_is_refused(value):
    with pytest.raises(ImproperlyConfigured, match="SOME_SECRET"):
        require_strong_secret("SOME_SECRET", value)


def test_a_long_random_secret_is_accepted():
    require_strong_secret("SOME_SECRET", STRONG)


def _start_production(**overrides):
    env = {
        **os.environ,
        "DJANGO_SECRET_KEY": STRONG,
        "DJANGO_ALLOWED_HOSTS": "api.example.com",
        "DATABASE_URL": "postgresql://u:p@db.invalid:5432/k",
        "REDIS_URL": "redis://redis.invalid:6379/0",
        "CELERY_BROKER_URL": "amqp://mq.invalid//",
        "AUTH_JWT_ALGORITHM": "HS256",
        "AUTH_JWT_SECRET": STRONG,
        "VOICE_WORKER_TOKEN": STRONG,
        "TEMPORAL_WORKER_TOKEN": STRONG,
        "MCP_CLIENT_SECRET": "",
        "MCP_SIGNING_KEY": "",
        "MCP_STORAGE_KEY": "",
        **overrides,
    }
    return subprocess.run(
        [sys.executable, "-c", "import config.settings.production"],
        env=env,
        cwd=settings.BASE_DIR,
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_production_starts_with_strong_secrets():
    started = _start_production()
    assert started.returncode == 0, started.stderr


@pytest.mark.parametrize(
    "name",
    [
        "DJANGO_SECRET_KEY",
        "AUTH_JWT_SECRET",
        "VOICE_WORKER_TOKEN",
        "TEMPORAL_WORKER_TOKEN",
        "MCP_CLIENT_SECRET",
        "MCP_SIGNING_KEY",
    ],
)
def test_production_refuses_each_published_secret(name):
    stopped = _start_production(**{name: "dev-something-change-me-at-least-32b"})
    assert stopped.returncode != 0
    assert f"{name} must be" in stopped.stderr

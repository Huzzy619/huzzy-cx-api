"""Test settings.

These are used by pytest. Redis-backed channel layers are replaced with an
in-memory layer so tests do not require a running Redis. PostgreSQL is still
required because the domain relies on real constraints and row locking.
"""

import os

from .base import *  # noqa: F403

DEBUG = False

# A developer's .env must not turn the pool on under test. Tests that need it
# enable it themselves.
DATABASES["default"].get("OPTIONS", {}).pop("pool", None)  # noqa: F405

# WhiteNoise is not needed under test and its staticfiles directory may not
# exist in a fresh checkout.
MIDDLEWARE = [m for m in MIDDLEWARE if "whitenoise" not in m]  # noqa: F405

# Avoid ManifestStaticFilesStorage lookups (DCR CSS is not collected in CI).
STORAGES = {
    "default": {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
    },
    "staticfiles": {
        "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage",
    },
}

CHANNEL_LAYERS = {
    "default": {"BACKEND": "channels.layers.InMemoryChannelLayer"},
}

# Use an in-memory cache so presence leases do not require a running Redis.
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
    },
}

# The read-model cache layer runs against the testcontainer Redis, under its own
# prefix, and is emptied after every test (see conftest.py). Leaving it on for
# the whole suite catches missing invalidations as stale reads.
CACHE_KEY_PREFIX = "cache-test"

# The shared test cache is not emptied between tests, so per-IP limits would add
# up across the suite. Tests of the limits turn them on (MOB-BE-60).
MOBILE_RATE_LIMITS_ENABLED = False
AUTH_SIGNUP_ATTEMPT_LIMIT = AUTH_LOGIN_IP_LIMIT = 100_000

# Celery runs eagerly in tests: tasks execute inline and results are returned
# directly, which keeps the outbox/task boundary testable without a broker.
CELERY_TASK_ALWAYS_EAGER = True
CELERY_TASK_EAGER_PROPAGATES = True

PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]

# Keep logs quiet and deterministic.
LOGGING_CONFIG = None

# Do not initialise exporters or instrumentors under pytest.
LOGFIRE_ENABLED = False

# The suite must never reach a third party, whatever the developer's .env holds.
# Messages go to the in-memory console senders; every outbound key is blank.
# Tests that need a provider set it with ``override_settings`` and fake clients.
EMAIL_PROVIDER = SMS_PROVIDER = WHATSAPP_PROVIDER = PUSH_PROVIDER = "console"
# Provider unit tests post to mocked HTTP with example.com recipients; the guard's
# own tests switch it back on with override_settings.
EMAIL_SUPPRESS_RESERVED_DOMAINS = False
# Same for phone: provider tests use mocked transports; guard tests override this.
PHONE_SANDBOX = False
MAILERSEND_API_KEY = ZEPTO_API_KEY = RESEND_API_KEY = EMAIL_PASSWORD = ""
EMAIL_SMTP_HOST = EMAIL_SMTP_PASSWORD = ""
TERMII_API_KEY = TWILIO_ACCOUNT_SID = TWILIO_AUTH_TOKEN = FCM_JSON_STR = ""
PAYSTACK_SECRET_KEY = SVIX_AUTH_TOKEN = TYPESAFE_API_KEY = MILVUS_TOKEN = ""
LOGFIRE_TOKEN = LANGSMITH_API_KEY = ""
DOCLING_SERVE_URL = DOCLING_SERVE_API_KEY = ""
POSTHOG_API_KEY = EMBEDDING_API_KEY = EMBEDDING_BASE_URL = MILVUS_URI = ""
# No test may place a call, dispatch an agent or touch a SIP trunk. Tests that
# need a LiveKit plane set one with fake values and a fake client.
LIVEKIT_URL = LIVEKIT_API_KEY = LIVEKIT_API_SECRET = LIVEKIT_SIP_URI = ""
LIVEKIT_CLOUD_PROJECT_URL = LIVEKIT_CLOUD_API_KEY = LIVEKIT_CLOUD_API_SECRET = ""
# The Temporal client is native code, so a local dev server must not be found.
TEMPORAL_ADDRESS = "temporal.invalid:7233"
# SDKs read provider keys from the process environment, past these settings.
for _name in list(os.environ):
    if _name.startswith("LIVEKIT_") or _name in {
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "GOOGLE_API_KEY",
        "DEEPGRAM_API_KEY",
        "CARTESIA_API_KEY",
        "ELEVEN_API_KEY",
    }:
        del os.environ[_name]
LANGSMITH_TRACING = False
# LangChain reads these from the process environment, not from Django settings.
os.environ["LANGSMITH_TRACING"] = os.environ["LANGCHAIN_TRACING_V2"] = "false"
os.environ.pop("LANGSMITH_API_KEY", None)

# Billing is linked to Lago automatically at signup and on top-up. Tests run
# Celery eagerly, so leaving the real credentials visible here would make every
# signup call the developer's local Lago. Individual billing tests opt in with
# ``override_settings`` and fake clients.
LAGO_API_URL = ""
LAGO_API_KEY = ""

# Chat-model calls are mocked or explicitly configured per test. Never let a
# developer's .env make the suite call a real provider.
AI_MODEL = ""
AI_GATEWAY_URL = AI_GATEWAY_API_KEY = ""
OPENAI_API_KEY = ""
TRANSCRIPTION_API_KEY = ""
ANTHROPIC_API_KEY = ""
GOOGLE_API_KEY = ""

# Ask Kora: in-memory checkpoints and a fixed runtime key.
ASSISTANT_CHECKPOINTER = "memory"
ASSISTANT_RUNTIME_KEY = "test-runtime-key"
ASSISTANT_PLAN_EXECUTOR = "inline"
ASSISTANT_BUILD_STEP_SECONDS = 0
ASSISTANT_VOICE_ENABLED = True

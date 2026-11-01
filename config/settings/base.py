"""Shared base settings for Kora CX.

Environment-specific modules import from here and override as needed.
Configuration is read from environment variables via django-environ so the
same image can run in every environment.
"""

from pathlib import Path

import environ

BASE_DIR = Path(__file__).resolve().parent.parent.parent

env = environ.Env()

# Load a local .env if present. Real environments inject variables directly
# and secrets always come from the platform secret manager in production.
environ.Env.read_env(BASE_DIR / ".env")

SECRET_KEY = env("DJANGO_SECRET_KEY", default="insecure-development-key")
DEBUG = env.bool("DJANGO_DEBUG", default=False)
ALLOWED_HOSTS = env.list("DJANGO_ALLOWED_HOSTS", default=["localhost", "127.0.0.1"])

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.postgres",
    # Third party
    "channels",
    # Domain applications
    "apps.common",
    "apps.organisations",
    "apps.identity",
    "apps.workforce",
    "apps.developer",
    "apps.contact_centres",
    "apps.agents",
    "apps.customers",
    "apps.interactions",
    "apps.telephony",
    "apps.routing",
    "apps.voice_agents",
    "apps.integrations",
    "apps.audit",
    "apps.campaigns",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "apps.common.middleware.CorrelationIdMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------
DATABASES = {
    "default": env.db(
        "DATABASE_URL",
        default="postgresql://kora:kora@localhost:5432/kora",
    ),
}
DATABASES["default"]["ATOMIC_REQUESTS"] = False
DATABASES["default"]["CONN_MAX_AGE"] = env.int("DB_CONN_MAX_AGE", default=60)

# ---------------------------------------------------------------------------
# Authentication
# ---------------------------------------------------------------------------
AUTH_USER_MODEL = "identity.User"

AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator",  # noqa: E501
    },
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# ---------------------------------------------------------------------------
# API authentication (bearer access JWT + HttpOnly refresh cookie)
# ---------------------------------------------------------------------------
AUTH_JWT_ALGORITHM = env("AUTH_JWT_ALGORITHM", default="HS256")
AUTH_JWT_SECRET = env(
    "AUTH_JWT_SECRET",
    default=env("AUTH_TOKEN_SECRET", default="dev-auth-jwt-secret-change-me"),
)
AUTH_JWT_PRIVATE_KEY = env("AUTH_JWT_PRIVATE_KEY", default="")
AUTH_JWT_PUBLIC_KEY = env("AUTH_JWT_PUBLIC_KEY", default="")
AUTH_ACCESS_TOKEN_TTL_SECONDS = env.int("AUTH_ACCESS_TOKEN_TTL_SECONDS", default=900)
AUTH_REFRESH_TOKEN_TTL_SECONDS = env.int(
    "AUTH_REFRESH_TOKEN_TTL_SECONDS", default=60 * 60 * 24 * 7
)
AUTH_MFA_TEMP_TOKEN_TTL_SECONDS = env.int(
    "AUTH_MFA_TEMP_TOKEN_TTL_SECONDS", default=300
)
AUTH_REFRESH_COOKIE_NAME = env("AUTH_REFRESH_COOKIE_NAME", default="kora_refresh")
AUTH_TOKEN_LEEWAY_SECONDS = env.int("AUTH_TOKEN_LEEWAY_SECONDS", default=10)
# Backward-compatible aliases used by older worker credential helpers/tests.
AUTH_TOKEN_SECRET = AUTH_JWT_SECRET
AUTH_TOKEN_ALGORITHM = AUTH_JWT_ALGORITHM
AUTH_TOKEN_MAX_LIFETIME_SECONDS = AUTH_ACCESS_TOKEN_TTL_SECONDS
AUTH_TOKEN_ISSUER = env("AUTH_TOKEN_ISSUER", default="")
AUTH_TOKEN_AUDIENCE = env("AUTH_TOKEN_AUDIENCE", default="")

# ---------------------------------------------------------------------------
# Internationalisation
# ---------------------------------------------------------------------------
LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

# ---------------------------------------------------------------------------
# Static files
# ---------------------------------------------------------------------------
STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {
        "BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage",
    },
}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# ---------------------------------------------------------------------------
# Cache / Redis
# ---------------------------------------------------------------------------
REDIS_URL = env("REDIS_URL", default="redis://localhost:6379/0")
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.redis.RedisCache",
        "LOCATION": REDIS_URL,
    },
}

# ---------------------------------------------------------------------------
# Django Channels
# ---------------------------------------------------------------------------
CHANNEL_LAYERS = {
    "default": {
        "BACKEND": "channels_redis.core.RedisChannelLayer",
        "CONFIG": {"hosts": [REDIS_URL]},
    },
}

# ---------------------------------------------------------------------------
# Celery
# ---------------------------------------------------------------------------
CELERY_BROKER_URL = env("CELERY_BROKER_URL", default="amqp://guest:guest@localhost:5672//")
CELERY_RESULT_BACKEND = env("CELERY_RESULT_BACKEND", default="redis://localhost:6379/1")
CELERY_TASK_ACKS_LATE = True
CELERY_TASK_REJECT_ON_WORKER_LOST = True
CELERY_TASK_DEFAULT_QUEUE = "default"
CELERY_TASK_ROUTES = {
    "workers.interaction_tasks.*": {"queue": "voice-events"},
    "workers.ai_tasks.*": {"queue": "ai-enrichment"},
    "workers.outbox_tasks.*": {"queue": "outbox"},
    "workers.campaign_tasks.*": {"queue": "voice-events"},
    "workers.retention_tasks.*": {"queue": "default"},
}
CELERY_TASK_TIME_LIMIT = env.int("CELERY_TASK_TIME_LIMIT", default=300)
CELERY_TASK_SOFT_TIME_LIMIT = env.int("CELERY_TASK_SOFT_TIME_LIMIT", default=270)

# ---------------------------------------------------------------------------
# CORS / CSRF
# ---------------------------------------------------------------------------
CSRF_TRUSTED_ORIGINS = env.list("CSRF_TRUSTED_ORIGINS", default=[])
CORS_ALLOWED_ORIGINS = env.list("CORS_ALLOWED_ORIGINS", default=[])

# ---------------------------------------------------------------------------
# Platform configuration
# ---------------------------------------------------------------------------
PUBLIC_API_BASE_URL = env("PUBLIC_API_BASE_URL", default="http://localhost:8000")
PUBLIC_WEBHOOK_BASE_URL = env("PUBLIC_WEBHOOK_BASE_URL", default="http://localhost:8000")

TELEPHONY_PROVIDER = env("TELEPHONY_PROVIDER", default="mock")
TELEPHONY_WEBHOOK_SECRET = env(
    "TELEPHONY_WEBHOOK_SECRET", default="mock-webhook-secret"
)
# Maximum accepted age of a signed webhook, to bound replay.
TELEPHONY_WEBHOOK_TOLERANCE_SECONDS = env.int(
    "TELEPHONY_WEBHOOK_TOLERANCE_SECONDS", default=300
)

# LiveKit SIP/room path. The worker dispatches into rooms created by inbound
# SIP calls; these are also used to verify LiveKit webhooks.
LIVEKIT_API_KEY = env("LIVEKIT_API_KEY", default="")
LIVEKIT_API_SECRET = env("LIVEKIT_API_SECRET", default="")
LIVEKIT_HOST = env("LIVEKIT_HOST", default="")
VOICE_AGENT_NAME = env("VOICE_AGENT_NAME", default="kora-voice-agent")

# ---------------------------------------------------------------------------
# Outbound dialling (campaigns and callbacks)
# ---------------------------------------------------------------------------
# The drive tick is idempotent and row-locked; these knobs bound how much one
# tick may place and how long an unanswered dial stays "dialing" before it is
# reconciled to "unknown".
CAMPAIGN_DRIVE_BATCH_SIZE = env.int(
    "CAMPAIGN_DRIVE_BATCH_SIZE", default=100
)
CAMPAIGN_DIAL_TIMEOUT_SECONDS = env.int(
    "CAMPAIGN_DIAL_TIMEOUT_SECONDS", default=120
)
CALLBACK_MAX_CONCURRENT_CALLS = env.int(
    "CALLBACK_MAX_CONCURRENT_CALLS", default=25
)
CALLBACK_MAX_ATTEMPTS = env.int("CALLBACK_MAX_ATTEMPTS", default=3)
CALLBACK_RETRY_AFTER_SECONDS = env.int(
    "CALLBACK_RETRY_AFTER_SECONDS", default=60
)

# ---------------------------------------------------------------------------
# Fintech / knowledge integrations
# ---------------------------------------------------------------------------
# When unset, the transaction adapter reports "unknown" and the knowledge
# provider returns no documents, so the voicebot never invents an answer.
FINTECH_TRANSACTION_BASE_URL = env("FINTECH_TRANSACTION_BASE_URL", default="")
FINTECH_TRANSACTION_API_KEY = env("FINTECH_TRANSACTION_API_KEY", default="")
FINTECH_TRANSACTION_TIMEOUT = env.float("FINTECH_TRANSACTION_TIMEOUT", default=5.0)

MILVUS_URI = env("MILVUS_URI", default="")
MILVUS_TOKEN = env("MILVUS_TOKEN", default="")
MILVUS_KNOWLEDGE_COLLECTION = env(
    "MILVUS_KNOWLEDGE_COLLECTION", default="kora_knowledge"
)
EMBEDDING_BASE_URL = env("EMBEDDING_BASE_URL", default="")
EMBEDDING_API_KEY = env("EMBEDDING_API_KEY", default="")
EMBEDDING_MODEL = env("EMBEDDING_MODEL", default="text-embedding-3-small")
EMBEDDING_TIMEOUT = env.float("EMBEDDING_TIMEOUT", default=5.0)

# Identity verification. The demo factor lets a caller be verified in
# development/tests; empty in production, where a real fintech verification
# provider must be configured.
IDENTITY_VERIFICATION_DEMO_CODE = env(
    "IDENTITY_VERIFICATION_DEMO_CODE", default=""
)
IDENTITY_VERIFICATION_MAX_ATTEMPTS = env.int(
    "IDENTITY_VERIFICATION_MAX_ATTEMPTS", default=3
)

AI_PROVIDER = env("AI_PROVIDER", default="")
AI_MODEL = env("AI_MODEL", default="")
# OpenAI-compatible chat endpoint and key used for post-call AI enrichment.
# When unset, summaries fall back to a deterministic rule-based result.
AI_BASE_URL = env("AI_BASE_URL", default="")
AI_API_KEY = env("AI_API_KEY", default="")
AI_SUMMARY_PROMPT_VERSION = env("AI_SUMMARY_PROMPT_VERSION", default="v1")

CELERY_BEAT_SCHEDULE = {
    "publish-outbox-events": {
        "task": "workers.outbox_tasks.publish_outbox_events",
        "schedule": 5.0,
    },
    "re-drive-failed-outbox-events": {
        "task": "workers.outbox_tasks.redrive_failed_outbox_events",
        "schedule": 60.0,
    },
    "enforce-recording-retention": {
        "task": "workers.retention_tasks.enforce_recording_retention",
        "schedule": 3600.0,
    },
    "drive-outbound-dialling": {
        "task": "workers.campaign_tasks.drive_outbound_dialling",
        "schedule": 15.0,
    },
}

# Service-to-service credential for the LiveKit voice worker. In production
# this is replaced by workload identity / short-lived credentials rather than a
# single long-lived shared secret.
VOICE_WORKER_TOKEN = env("VOICE_WORKER_TOKEN", default="dev-voice-worker-token")
# Lifetime of session-bound worker credentials minted for the LiveKit worker.
VOICE_WORKER_TOKEN_TTL_SECONDS = int(
    env("VOICE_WORKER_TOKEN_TTL_SECONDS", default="900")
)
VOICE_ENGINE_PROVIDER = env("VOICE_ENGINE_PROVIDER", default="livekit")

OBJECT_STORAGE_BUCKET = env("OBJECT_STORAGE_BUCKET", default="")
OBJECT_STORAGE_REGION = env("OBJECT_STORAGE_REGION", default="")

# Local platform (S02). Mockoon and Temporal are wired here; the tool proxy
# and workflow starter land in later sprints. Empty Svix values stay off the
# voice worker.
USE_ENTERPRISE_MOCK = env.bool("USE_ENTERPRISE_MOCK", default=False)
ENTERPRISE_MOCK_BASE_URL = env("ENTERPRISE_MOCK_BASE_URL", default="")
TEMPORAL_ADDRESS = env("TEMPORAL_ADDRESS", default="localhost:7233")
TEMPORAL_NAMESPACE = env("TEMPORAL_NAMESPACE", default="default")
TEMPORAL_TASK_QUEUE = env("TEMPORAL_TASK_QUEUE", default="kora.health")
TEMPORAL_POSTCALL = env("TEMPORAL_POSTCALL", default="off")
SVIX_AUTH_TOKEN = env("SVIX_AUTH_TOKEN", default="")
SVIX_OPERATIONAL_WEBHOOK_SECRET = env(
    "SVIX_OPERATIONAL_WEBHOOK_SECRET", default=""
)
LIVEKIT_URL = env("LIVEKIT_URL", default="")
AWS_S3_ENDPOINT_URL = env("AWS_S3_ENDPOINT_URL", default="")
AWS_ACCESS_KEY_ID = env("AWS_ACCESS_KEY_ID", default="")
AWS_SECRET_ACCESS_KEY = env("AWS_SECRET_ACCESS_KEY", default="")
MINIO_ROOT_USER = env("MINIO_ROOT_USER", default="")
MINIO_ROOT_PASSWORD = env("MINIO_ROOT_PASSWORD", default="")
LOGFIRE_TOKEN = env("LOGFIRE_TOKEN", default="")

# Presence leases expire so an abandoned browser cannot leave an agent
# available forever.
AGENT_PRESENCE_TTL_SECONDS = env.int("AGENT_PRESENCE_TTL_SECONDS", default=60)

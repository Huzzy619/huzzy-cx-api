"""Shared base settings for Kora CX.

Environment-specific modules import from here and override as needed.
Configuration is read from environment variables via django-environ so the
same image can run in every environment.
"""

from pathlib import Path
from typing import Any, cast

import environ

from config.db_pool import apply_db_pool, apply_managed_db_options
from config.redis import celery_redis_ssl

BASE_DIR = Path(__file__).resolve().parent.parent.parent

env = environ.Env()

# Load a local .env if present. Real environments inject variables directly
# and secrets always come from the platform secret manager in production.
environ.Env.read_env(BASE_DIR / ".env")


def env_list(name: str, *, default: list[str]) -> list[str]:
    """Read a comma-separated list, falling back to ``default`` when unset."""

    value = env.str(name, default="")
    if not value:
        return default

    return [item.strip() for item in value.split(",") if item.strip()]


def env_json(name: str, *, default: Any) -> Any:
    """Read a JSON value, falling back to ``default`` when unset."""

    return env.json(name, default=default)


def env_db(name: str, *, default: str) -> dict[str, Any]:
    """Read a database URL into Django's connection dictionary."""

    return cast(dict[str, Any], env.db_url_config(env.str(name, default=default)))


SECRET_KEY = env.str("DJANGO_SECRET_KEY", default="insecure-development-key")
DEBUG = env.bool("DJANGO_DEBUG", default=False)
ALLOWED_HOSTS = env_list("DJANGO_ALLOWED_HOSTS", default=["localhost", "127.0.0.1"])

INSTALLED_APPS = [
    # Backoffice first so its admin/index.html wins over Unfold's.
    "backoffice",
    "unfold",
    "unfold.contrib.filters",
    "unfold.contrib.forms",
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.postgres",
    # Third party
    "channels",
    "corsheaders",
    # Django Control Room (base → panels → hub last)
    "dj_control_room_base",
    "dj_redis_panel",
    "dj_cache_panel",
    "dj_celery_panel",
    "backoffice.control_room.org_console",
    "backoffice.control_room.billing_ops",
    "backoffice.control_room.telephony_ops",
    "backoffice.control_room.platform_health",
    "backoffice.control_room.integrations_ops",
    "dj_control_room",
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
    "apps.messaging",
    "apps.routing",
    "apps.voice_agents",
    "apps.ai_core",
    "apps.integrations",
    "apps.audit",
    "apps.campaigns",
    "apps.notifications",
    "apps.actions",
    "apps.workflows",
    "apps.billing",
    "apps.activation",
    "apps.leads",
    "apps.assistant",
    "apps.tickets",
    "apps.connections",
    "apps.connected_apps",
    "apps.mcp_server",
    "apps.public_demo",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "apps.common.middleware.CorrelationIdMiddleware",
    "apps.common.client.ClientMiddleware",
    "apps.common.idempotency.IdempotencyMiddleware",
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
    "default": env_db(
        "DATABASE_URL",
        default="postgresql://kora:kora@localhost:5432/kora",
    ),
}
DATABASES["default"]["ATOMIC_REQUESTS"] = False
DATABASES["default"]["CONN_MAX_AGE"] = env.int("DB_CONN_MAX_AGE", default=60)
# Off unless DB_POOL_MAX_SIZE is set (the API only). Keep the total under the
# server's limit: API replicas x uvicorn workers x max size, plus Celery and
# admin sessions, below max_connections (100 locally).
apply_db_pool(
    DATABASES["default"],
    max_size=env.int("DB_POOL_MAX_SIZE", default=0),
    min_size=env.int("DB_POOL_MIN_SIZE", default=2),
    timeout=env.float("DB_POOL_TIMEOUT", default=5),
)
# Requests one API process may have waiting before it answers 503 to new ones
# (apps/common/overload.py). 0 turns this off.
MAX_WAITING_REQUESTS = env.int("MAX_WAITING_REQUESTS", default=100)
# Managed Postgres: DB_SSLMODE=require (or verify-full with DB_SSLROOTCERT).
# DB_EXTERNAL_POOLER=true when DATABASE_URL points at PgBouncer in transaction
# mode (Neon "-pooler" host, Supabase pooler, RDS Proxy).
apply_managed_db_options(
    DATABASES["default"],
    sslmode=env.str("DB_SSLMODE", default=""),
    sslrootcert=env.str("DB_SSLROOTCERT", default=""),
    external_pooler=env.bool("DB_EXTERNAL_POOLER", default=False),
)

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
# Serve the whole API description at /api/v1/docs, internal routes included.
API_DOCS_ENABLED = env.bool("API_DOCS_ENABLED", default=False)
AUTH_JWT_ALGORITHM = env.str("AUTH_JWT_ALGORITHM", default="HS256")
AUTH_JWT_SECRET = env.str(
    "AUTH_JWT_SECRET",
    default=env.str("AUTH_TOKEN_SECRET", default="dev-auth-jwt-secret-change-me"),
)
AUTH_JWT_PRIVATE_KEY = env.str("AUTH_JWT_PRIVATE_KEY", default="")
AUTH_JWT_PUBLIC_KEY = env.str("AUTH_JWT_PUBLIC_KEY", default="")
AUTH_ACCESS_TOKEN_TTL_SECONDS = env.int("AUTH_ACCESS_TOKEN_TTL_SECONDS", default=900)
AUTH_REFRESH_TOKEN_TTL_SECONDS = env.int(
    "AUTH_REFRESH_TOKEN_TTL_SECONDS", default=60 * 60 * 24 * 7
)
AUTH_MFA_TEMP_TOKEN_TTL_SECONDS = env.int(
    "AUTH_MFA_TEMP_TOKEN_TTL_SECONDS", default=300
)
AUTH_REFRESH_COOKIE_NAME = env.str("AUTH_REFRESH_COOKIE_NAME", default="kora_refresh")
# Mobile sessions (research/mobile MOB-SEC-04): the refresh token slides for 30 days
# and the device must sign in again after 90 days regardless.
AUTH_MOBILE_REFRESH_TOKEN_TTL_SECONDS = env.int(
    "AUTH_MOBILE_REFRESH_TOKEN_TTL_SECONDS", default=60 * 60 * 24 * 30
)
AUTH_MOBILE_SESSION_MAX_AGE_SECONDS = env.int(
    "AUTH_MOBILE_SESSION_MAX_AGE_SECONDS", default=60 * 60 * 24 * 90
)
# Oldest supported app build per platform (MOB-BE-03); older builds get 426.
MOBILE_MIN_VERSION = {
    "ios": env.str("MOBILE_MIN_VERSION_IOS", default="0.0.0"),
    "android": env.str("MOBILE_MIN_VERSION_ANDROID", default="0.0.0"),
}
MOBILE_STORE_URLS = {
    "ios": env.str("MOBILE_STORE_URL_IOS", default=""),
    "android": env.str("MOBILE_STORE_URL_ANDROID", default=""),
}
# GET /api/v1/mobile/config (MOB-BE-04). Flags and kill switches are JSON in the env,
# e.g. MOBILE_FEATURE_FLAGS='{"calling": true}' and MOBILE_KILL_SWITCHES='["calling"]'.
MOBILE_FEATURE_FLAGS = env_json("MOBILE_FEATURE_FLAGS", default={})
MOBILE_KILL_SWITCHES = env_json("MOBILE_KILL_SWITCHES", default=[])
MOBILE_POLLING_SECONDS = {
    "queue_metrics": env.int("MOBILE_POLL_QUEUE_METRICS_SECONDS", default=15),
    "inbox": env.int("MOBILE_POLL_INBOX_SECONDS", default=60),
    "offline_fallback": env.int("MOBILE_POLL_FALLBACK_SECONDS", default=30),
}
MOBILE_SUPPORT_LINKS = {
    "help": env.str("MOBILE_HELP_URL", default=""),
    "status": env.str("MOBILE_STATUS_URL", default=""),
    "privacy": env.str("MOBILE_PRIVACY_URL", default=""),
    "email": env.str("MOBILE_SUPPORT_EMAIL", default=""),
}
# Per-user and per-IP limits on the phone app's endpoints (MOB-BE-60).
MOBILE_RATE_LIMITS_ENABLED = env.bool("MOBILE_RATE_LIMITS_ENABLED", default=True)
# App Attest and Play Integrity (MOB-BE-61): the result is stored on the device
# session as a signal. Empty settings mean the check reports "unavailable".
# App ids are "<team id>.<bundle id>", comma separated.
APP_ATTEST_APP_IDS = env_list("APP_ATTEST_APP_IDS", default=[])
# Accept App Attest's development environment (debug builds).
APP_ATTEST_ALLOW_DEVELOPMENT = env.bool("APP_ATTEST_ALLOW_DEVELOPMENT", default=False)
PLAY_INTEGRITY_PACKAGES = env_list("PLAY_INTEGRITY_PACKAGES", default=[])
# Service-account JSON with access to the Play Integrity API.
PLAY_INTEGRITY_SERVICE_ACCOUNT = env_json("PLAY_INTEGRITY_SERVICE_ACCOUNT", default={})
WORKSPACE_RESUME_BUFFER = env.bool("WORKSPACE_RESUME_BUFFER", default=True)
# Push goes only to app builds of this environment (MOB-PUSH-07): a dev API never
# pushes to staging/production installs, and vice versa.
PUSH_APP_ENVIRONMENT = env.str("PUSH_APP_ENVIRONMENT", default="production")
AUTH_TOKEN_LEEWAY_SECONDS = env.int("AUTH_TOKEN_LEEWAY_SECONDS", default=10)
# Backward-compatible aliases used by older worker credential helpers/tests.
AUTH_TOKEN_SECRET = AUTH_JWT_SECRET
AUTH_TOKEN_ALGORITHM = AUTH_JWT_ALGORITHM
AUTH_TOKEN_MAX_LIFETIME_SECONDS = AUTH_ACCESS_TOKEN_TTL_SECONDS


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
REDIS_URL = env.str("REDIS_URL", default="redis://localhost:6379/0")
# Optional per-job Redis (see config/redis.py); blank means REDIS_URL.
REDIS_CACHE_URL = env.str("REDIS_CACHE_URL", default="")
REDIS_CHANNELS_URL = env.str("REDIS_CHANNELS_URL", default="")
REDIS_STATE_URL = env.str("REDIS_STATE_URL", default="")
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.redis.RedisCache",
        "LOCATION": REDIS_CACHE_URL or REDIS_URL,
    },
}

# Read-model cache layer (apps/common/cache_layer). It shares the Redis above,
# so nothing is evicted by policy: every cache key carries a TTL instead.
CACHE_LAYER_ENABLED = env.bool("CACHE_LAYER_ENABLED", default=True)
CACHE_KEY_PREFIX = env.str("CACHE_KEY_PREFIX", default="cache")
# Bump to orphan every cached value after a breaking change to what is stored.
CACHE_SCHEMA_VERSION = env.int("CACHE_SCHEMA_VERSION", default=1)
CACHE_DEFAULT_TTL = env.int("CACHE_DEFAULT_TTL", default=300)
# A slow Redis must never slow a request: past this, a read counts as a miss.
CACHE_SOCKET_TIMEOUT = env.float("CACHE_SOCKET_TIMEOUT", default=0.5)
CACHE_CONNECT_TIMEOUT = env.float("CACHE_CONNECT_TIMEOUT", default=1.0)

# ---------------------------------------------------------------------------
# Django Channels
# ---------------------------------------------------------------------------
from config.channel_layer import channel_layer_hosts  # noqa: E402

CHANNEL_LAYERS = {
    "default": {
        "BACKEND": "channels_redis.core.RedisChannelLayer",
        "CONFIG": {"hosts": channel_layer_hosts(REDIS_CHANNELS_URL or REDIS_URL)},
    },
}

# ---------------------------------------------------------------------------
# Celery
# ---------------------------------------------------------------------------
CELERY_BROKER_URL = env.str(
    "CELERY_BROKER_URL", default="amqp://guest:guest@localhost:5672//"
)
CELERY_RESULT_BACKEND = env.str(
    "CELERY_RESULT_BACKEND", default="redis://localhost:6379/1"
)
# rediss:// (managed Redis with TLS) needs certificate checking set explicitly.
CELERY_BROKER_USE_SSL = celery_redis_ssl(CELERY_BROKER_URL)
CELERY_REDIS_BACKEND_USE_SSL = celery_redis_ssl(CELERY_RESULT_BACKEND)
CELERY_TASK_ACKS_LATE = True
CELERY_TASK_REJECT_ON_WORKER_LOST = True
CELERY_TASK_DEFAULT_QUEUE = "default"
CELERY_TASK_ROUTES = {
    "workers.interaction_tasks.*": {"queue": "voice-events"},
    "workers.ai_tasks.*": {"queue": "ai-enrichment"},
    # Live summaries are for someone watching now: not behind enrichment work.
    "workers.assistant_tasks.refresh_live_summaries": {"queue": "voice-events"},
    "workers.assistant_tasks.deliver_due_reminders": {"queue": "voice-events"},
    "workers.assistant_tasks.revert_due_steps": {"queue": "voice-events"},
    "workers.assistant_tasks.*": {"queue": "ai-enrichment"},
    "workers.outbox_tasks.*": {"queue": "outbox"},
    "workers.campaign_tasks.*": {"queue": "voice-events"},
    "workers.retention_tasks.*": {"queue": "default"},
    # Ending a call on time must not wait behind slow work.
    "workers.public_demo_tasks.close_finished_demo_calls": {"queue": "voice-events"},
    "workers.public_demo_tasks.*": {"queue": "default"},
    "workers.billing_tasks.*": {"queue": "default"},
    "workers.knowledge_tasks.*": {"queue": "default"},
    "workers.cache_tasks.*": {"queue": "default"},
    # S31 test-suite runs: their own queue so long simulations never delay
    # desk events. Workers must consume it (docker-compose -Q list).
    "workers.suite_tasks.*": {"queue": "suite-runs"},
    # A slow help desk must not delay other work.
    "workers.ticket_tasks.*": {"queue": "tickets"},
    "workers.connection_tasks.*": {"queue": "tickets"},
}
CELERY_TASK_TIME_LIMIT = env.int("CELERY_TASK_TIME_LIMIT", default=300)
CELERY_TASK_SOFT_TIME_LIMIT = env.int("CELERY_TASK_SOFT_TIME_LIMIT", default=270)

# ---------------------------------------------------------------------------
# CORS / CSRF
# ---------------------------------------------------------------------------
CSRF_TRUSTED_ORIGINS = env_list("CSRF_TRUSTED_ORIGINS", default=[])
CORS_ALLOWED_ORIGINS = env_list("CORS_ALLOWED_ORIGINS", default=[])
# The browser console authenticates against the API directly, so the refresh
# cookie must travel on credentialed cross-origin requests.
CORS_ALLOW_CREDENTIALS = True
CORS_ALLOW_HEADERS = [
    "accept",
    "authorization",
    "content-type",
    "user-agent",
    "x-csrftoken",
    "x-requested-with",
    "x-correlation-id",
    "idempotency-key",
    "x-kora-client",
]
CORS_EXPOSE_HEADERS = ["X-Correlation-Id"]
CORS_PREFLIGHT_MAX_AGE = 600
# Region used when a caller supplies a national-format phone number.
PHONENUMBER_DEFAULT_REGION = env.str("PHONENUMBER_DEFAULT_REGION", default="NG")
# The API's routes never end in a slash, so never redirect to add one.
APPEND_SLASH = False

# ---------------------------------------------------------------------------
# Platform configuration
# ---------------------------------------------------------------------------
PUBLIC_API_BASE_URL = env.str("PUBLIC_API_BASE_URL", default="http://localhost:8000")
PUBLIC_WEBHOOK_BASE_URL = env.str(
    "PUBLIC_WEBHOOK_BASE_URL", default="http://localhost:8000"
)
# The API address shown in the developer docs (docs/). Always the live one, so it
# does not follow PUBLIC_API_BASE_URL. Change it to https://api.kora.cx once the
# API is hosted there, then run: python manage.py export_public_openapi
DEVELOPER_DOCS_API_URL = env.str(
    "DEVELOPER_DOCS_API_URL", default="https://koracx.vercel.app"
)

TELEPHONY_PROVIDER = env.str("TELEPHONY_PROVIDER", default="livekit")
# Maximum accepted age of a signed webhook, to bound replay.
TELEPHONY_WEBHOOK_TOLERANCE_SECONDS = env.int(
    "TELEPHONY_WEBHOOK_TOLERANCE_SECONDS", default=300
)

# LiveKit SIP/room path. The worker dispatches into rooms created by inbound
# SIP calls; these are also used to verify LiveKit webhooks.
LIVEKIT_API_KEY = env.str("LIVEKIT_API_KEY", default="")
LIVEKIT_API_SECRET = env.str("LIVEKIT_API_SECRET", default="")
# Public SIP URI Twilio Origination must reach
# (e.g. sip:sip.example.com:5060;transport=tcp).
LIVEKIT_SIP_URI = env.str("LIVEKIT_SIP_URI", default="")
VOICE_AGENT_NAME = env.str("VOICE_AGENT_NAME", default="kora-voice-agent")
# Ids of the CUSTOM_ENDPOINTS registered on the voice workers. Ids only: the
# URLs and keys stay on the workers. Publishing rejects any other id.
VOICE_CUSTOM_ENDPOINT_IDS = env_list("VOICE_CUSTOM_ENDPOINT_IDS", default=[])

LIVEKIT_CLOUD_API_KEY = env.str("LIVEKIT_CLOUD_API_KEY", default="")
LIVEKIT_CLOUD_API_SECRET = env.str("LIVEKIT_CLOUD_API_SECRET", default="")
# Cloud project ws/http URL for Connector APIs (WhatsApp). Distinct from agents-api.
LIVEKIT_CLOUD_PROJECT_URL = env.str("LIVEKIT_CLOUD_PROJECT_URL", default="")
# Optional Meta app secret for X-Hub-Signature-256 on WhatsApp call webhooks.
META_APP_SECRET = env.str("META_APP_SECRET", default="")
# WhatsApp voice (Cloud Connector): platform kill-switch + flat credit price.
WHATSAPP_VOICE_PLATFORM_ENABLED = env.bool(
    "WHATSAPP_VOICE_PLATFORM_ENABLED", default=True
)
WHATSAPP_VOICE_CREDITS_PER_CALL = env.int("WHATSAPP_VOICE_CREDITS_PER_CALL", default=40)

# Agent Studio test suites (S31, STUDIO-33a owner decision 27 Nov 2026).
SUITE_TEXT_MONTHLY_ALLOWANCE = env.int("SUITE_TEXT_MONTHLY_ALLOWANCE", default=500)
SUITE_TEXT_RUN_CREDITS = env.int("SUITE_TEXT_RUN_CREDITS", default=25)
SUITE_AUDIO_RUN_CREDITS = env.int("SUITE_AUDIO_RUN_CREDITS", default=80)
# AI messaging: the agent on WhatsApp and chat. Each plan includes credits every
# month; past them, replies are charged to the credit balance.
AI_MESSAGING_MONTHLY_CREDITS = {
    "starter": env.int("AI_MESSAGING_CREDITS_STARTER", default=5_000),
    "business": env.int("AI_MESSAGING_CREDITS_BUSINESS", default=15_000),
    "enterprise": env.int("AI_MESSAGING_CREDITS_ENTERPRISE", default=40_000),
}
# Credits per 1,000 model tokens (input and output together).
TEXT_AGENT_CREDITS_PER_1K_TOKENS = env.float(
    "TEXT_AGENT_CREDITS_PER_1K_TOKENS", default=1.0
)
# The API stops a turn first; the worker waits a little longer (_TURN_TIMEOUT).
TEXT_AGENT_TURN_SECONDS = env.int("TEXT_AGENT_TURN_SECONDS", default=110)
# History in estimated tokens before older messages are summarised.
TEXT_AGENT_COMPACT_AFTER_TOKENS = env.int(
    "TEXT_AGENT_COMPACT_AFTER_TOKENS", default=8_000
)
# Deterministic "scripted" model for suite runs (dev and e2e only): an agent
# whose config model is "scripted" uses it instead of a real provider.
AI_SCRIPTED_MODEL_ENABLED = env.bool("AI_SCRIPTED_MODEL_ENABLED", default=DEBUG)
# LangChain init_chat_model reads these directly from the environment.
OPENAI_API_KEY = env.str("OPENAI_API_KEY", default="")
ANTHROPIC_API_KEY = env.str("ANTHROPIC_API_KEY", default="")
GOOGLE_API_KEY = env.str("GOOGLE_API_KEY", default="")
# Voice notes customers send. Any server with an OpenAI-compatible
# /audio/transcriptions route works.
TRANSCRIPTION_BASE_URL = env.str(
    "TRANSCRIPTION_BASE_URL", default="https://api.openai.com/v1"
)
TRANSCRIPTION_MODEL = env.str("TRANSCRIPTION_MODEL", default="whisper-1")
TRANSCRIPTION_API_KEY = env.str("TRANSCRIPTION_API_KEY", default="") or OPENAI_API_KEY

# ---------------------------------------------------------------------------
# Lago (S13 self-hosted) — commercial rating; OrgCreditWallet stays request-path
# ---------------------------------------------------------------------------
LAGO_API_URL = env.str("LAGO_API_URL", default="")
LAGO_API_KEY = env.str("LAGO_API_KEY", default="")
LAGO_WEBHOOK_SECRET = env.str("LAGO_WEBHOOK_SECRET", default="")
LAGO_PLAN_CODE = env.str("LAGO_PLAN_CODE", default="kora_default")
LAGO_WALLET_CODE = env.str("LAGO_WALLET_CODE", default="kora_prepaid")
LAGO_WALLET_RATE_AMOUNT = env.str("LAGO_WALLET_RATE_AMOUNT", default="1")
LAGO_DEFAULT_CURRENCY = env.str("LAGO_DEFAULT_CURRENCY", default="NGN")
# Which PaymentGateway (apps/billing/payment_gateways) takes local-currency payments.
PAYMENT_GATEWAY = env.str("PAYMENT_GATEWAY", default="paystack")
PAYSTACK_BASE_URL = env.str("PAYSTACK_BASE_URL", default="https://api.paystack.co")
PAYSTACK_SECRET_KEY = env.str("PAYSTACK_SECRET_KEY", default="")
PAYSTACK_PUBLIC_KEY = env.str("PAYSTACK_PUBLIC_KEY", default="")

# ---------------------------------------------------------------------------
# Outbound dialling (campaigns and callbacks)
# ---------------------------------------------------------------------------
# The drive tick is idempotent and row-locked; these knobs bound how much one
# tick may place and how long an unanswered dial stays "dialing" before it is
# reconciled to "unknown".
CAMPAIGN_DRIVE_BATCH_SIZE = env.int("CAMPAIGN_DRIVE_BATCH_SIZE", default=100)
CAMPAIGN_DIAL_TIMEOUT_SECONDS = env.int("CAMPAIGN_DIAL_TIMEOUT_SECONDS", default=120)
CALLBACK_MAX_CONCURRENT_CALLS = env.int("CALLBACK_MAX_CONCURRENT_CALLS", default=25)
CALLBACK_MAX_ATTEMPTS = env.int("CALLBACK_MAX_ATTEMPTS", default=3)
CALLBACK_RETRY_AFTER_SECONDS = env.int("CALLBACK_RETRY_AFTER_SECONDS", default=60)

# ---------------------------------------------------------------------------
# Knowledge integrations
# ---------------------------------------------------------------------------
# When unset, the knowledge provider returns no documents, so the voicebot
# never invents an answer.
# Knowledge vector store (apps/integrations/vector_store): milvus (self-hosted or
# Zilliz Cloud via MILVUS_URI + MILVUS_TOKEN).
VECTOR_STORE = env.str("VECTOR_STORE", default="milvus")
MILVUS_URI = env.str("MILVUS_URI", default="")
MILVUS_TOKEN = env.str("MILVUS_TOKEN", default="")
MILVUS_KNOWLEDGE_COLLECTION = env.str(
    "MILVUS_KNOWLEDGE_COLLECTION", default="kora_knowledge"
)
# Ask Kora conversation search (ASK-CI-30).
MILVUS_INTERACTION_COLLECTION = env.str(
    "MILVUS_INTERACTION_COLLECTION", default="kora_interaction_chunks"
)
EMBEDDING_BASE_URL = env.str("EMBEDDING_BASE_URL", default="")
EMBEDDING_API_KEY = env.str("EMBEDDING_API_KEY", default="")
EMBEDDING_MODEL = env.str("EMBEDDING_MODEL", default="text-embedding-3-small")
EMBEDDING_TIMEOUT = env.float("EMBEDDING_TIMEOUT", default=5.0)
# Document conversion runs in docling-serve. Without a URL, uploads and URL
# imports fail with DoclingNotConfigured.
DOCLING_SERVE_URL = env.str("DOCLING_SERVE_URL", default="")
DOCLING_SERVE_API_KEY = env.str("DOCLING_SERVE_API_KEY", default="")
# A document still pending after this long is marked failed.
DOCLING_CONVERSION_TIMEOUT_SECONDS = env.int(
    "DOCLING_CONVERSION_TIMEOUT_SECONDS", default=900
)

# CRMs businesses can sign in to. Kora is registered once with each; while these
# are empty the CRM is shown as coming soon.
HUBSPOT_CLIENT_ID = env.str("HUBSPOT_CLIENT_ID", default="")
HUBSPOT_CLIENT_SECRET = env.str("HUBSPOT_CLIENT_SECRET", default="")
ZOHO_CLIENT_ID = env.str("ZOHO_CLIENT_ID", default="")
ZOHO_CLIENT_SECRET = env.str("ZOHO_CLIENT_SECRET", default="")

# Identity verification. The demo factor lets a caller be verified in
# development/tests; empty in production, where a real fintech verification
# provider must be configured.
IDENTITY_VERIFICATION_DEMO_CODE = env.str("IDENTITY_VERIFICATION_DEMO_CODE", default="")
IDENTITY_VERIFICATION_MAX_ATTEMPTS = env.int(
    "IDENTITY_VERIFICATION_MAX_ATTEMPTS", default=3
)

# Chat model selection for API-side LLM calls (post-call summary, chat test,
# prompt refine). Use the LangChain "provider:model" form, e.g.
# "openai:gpt-4o-mini" / "anthropic:claude-sonnet-4-5".
# Keys come from OPENAI_API_KEY / ANTHROPIC_API_KEY / GOOGLE_API_KEY above.
AI_MODEL = env.str("AI_MODEL", default="")
# A cheap model for small jobs (sorting, titles, short summaries), and the model
# that summarises and grades finished conversations. Blank uses AI_MODEL.
AI_MODEL_SMALL = env.str("AI_MODEL_SMALL", default="")
AI_MODEL_AFTER_CALL = env.str("AI_MODEL_AFTER_CALL", default="")
# Optional gateway for that provider: an OpenAI-compatible server (vLLM, Ollama,
# LiteLLM, OpenRouter, Azure AI Foundry) with "openai:<model>", or a proxy for
# the others. AI_GATEWAY_API_KEY is the gateway's key (used only with a gateway
# URL); blank uses the provider key.
AI_GATEWAY_URL = env.str("AI_GATEWAY_URL", default="")
AI_GATEWAY_API_KEY = env.str("AI_GATEWAY_API_KEY", default="")

# Ask Kora. The CopilotKit runtime in the web app calls the AG-UI view with
# this shared key as well as the user's own bearer token; blank turns the view
# off. LangGraph checkpoints live in their own schema of the main database,
# created by the assistant migrations.
ASSISTANT_RUNTIME_KEY = env.str("ASSISTANT_RUNTIME_KEY", default="")
# Load Ask Kora's libraries before the API accepts requests, so the first
# question does not hold everyone else up. Off in development: it slows reloads.
ASSISTANT_LOAD_AT_START = env.bool("ASSISTANT_LOAD_AT_START", default=False)
ASSISTANT_CHECKPOINT_SCHEMA = env.str(
    "ASSISTANT_CHECKPOINT_SCHEMA", default="assistant_lg"
)
# "postgres" in every running process; tests use "memory".
ASSISTANT_CHECKPOINTER = env.str("ASSISTANT_CHECKPOINTER", default="postgres")
# Model tiers (ASK-DEC-04); blank FAST uses AI_MODEL_SMALL, others AI_MODEL.
ASSISTANT_MODEL_FAST = env.str("ASSISTANT_MODEL_FAST", default="")
ASSISTANT_MODEL_MAIN = env.str("ASSISTANT_MODEL_MAIN", default="")
ASSISTANT_MODEL_DEEP = env.str("ASSISTANT_MODEL_DEEP", default="")
# Runs at once in one API process; more get 429 (ASK-ARCH-02).
ASSISTANT_MAX_CONCURRENT_RUNS = env.int("ASSISTANT_MAX_CONCURRENT_RUNS", default=20)
# Credits an organisation may spend per day (UTC); 0 means no cap. Over the
# cap Ask Kora gives short answers without tools and says so (ASK-QA-42).
ASSISTANT_DAILY_CREDIT_CAP = env.int("ASSISTANT_DAILY_CREDIT_CAP", default=5000)
# Credits per 1,000 model tokens (input and output together).
ASSISTANT_CREDITS_PER_1K_TOKENS = env.float(
    "ASSISTANT_CREDITS_PER_1K_TOKENS", default=1.0
)
# Messages per user and per organisation (ASK-QA-40).
ASSISTANT_USER_MESSAGES_PER_10_MIN = env.int(
    "ASSISTANT_USER_MESSAGES_PER_10_MIN", default=30
)
ASSISTANT_USER_MESSAGES_PER_DAY = env.int(
    "ASSISTANT_USER_MESSAGES_PER_DAY", default=300
)
ASSISTANT_ORG_MESSAGES_PER_DAY = env.int("ASSISTANT_ORG_MESSAGES_PER_DAY", default=5000)
# History the model sees, in estimated tokens, before older turns are
# summarised (ASK-QA-41). The checkpoint always keeps every message.
ASSISTANT_COMPACT_AFTER_TOKENS = env.int(
    "ASSISTANT_COMPACT_AFTER_TOKENS", default=40000
)
# Where approved Ask Kora plans run: temporal (kora.assistant) or inline.
ASSISTANT_PLAN_EXECUTOR = env.str("ASSISTANT_PLAN_EXECUTOR", default="temporal")
# AK13: the pause between pieces when Kora builds an agent or a workflow, so
# the person watching the page sees it come together.
ASSISTANT_BUILD_STEP_SECONDS = env.float("ASSISTANT_BUILD_STEP_SECONDS", default=0.7)

# Voice mode and dictation (AK15, ASK-VOICE-23). Off until the voice worker for
# Ask Kora runs (compose profile `assistant-voice`).
ASSISTANT_VOICE_ENABLED = env.bool("ASSISTANT_VOICE_ENABLED", default=False)
ASSISTANT_VOICE_AGENT_NAME = env.str(
    "ASSISTANT_VOICE_AGENT_NAME", default="kora-assistant"
)
ASSISTANT_VOICE_TOKEN_JOIN_SECONDS = env.int(
    "ASSISTANT_VOICE_TOKEN_JOIN_SECONDS", default=600
)
ASSISTANT_VOICE_TTS_VOICE = env.str("ASSISTANT_VOICE_TTS_VOICE", default="")
# Credits per minute of voice mode, counted against ASSISTANT_DAILY_CREDIT_CAP
# with model credits. Dictation costs a quarter of it (speech-to-text only).
ASSISTANT_CREDITS_PER_VOICE_MINUTE = env.float(
    "ASSISTANT_CREDITS_PER_VOICE_MINUTE", default=4.0
)
# A session is never charged for longer than the worker lets it run.
ASSISTANT_VOICE_MAX_SECONDS = env.int("ASSISTANT_VOICE_MAX_SECONDS", default=1860)

# Seconds an escalation offer rings before it returns to the queue (INT-62).
OFFER_TIMEOUT_SECONDS = env.int("OFFER_TIMEOUT_SECONDS", default=45)

CELERY_BEAT_SCHEDULE = {
    # Ask Kora conversation search: index what finished in the last minute.
    "assistant-index-conversations": {
        "task": "workers.assistant_tasks.index_recent_conversations",
        "schedule": 60.0,
    },
    # Each pass refreshes only watched, live conversations that are due (AK06).
    "assistant-live-summaries": {
        "task": "workers.assistant_tasks.refresh_live_summaries",
        "schedule": 10.0,
    },
    # Reminders Ask Kora set for users (AK07).
    "assistant-reminders": {
        "task": "workers.assistant_tasks.deliver_due_reminders",
        "schedule": 30.0,
    },
    "assistant-reverts": {
        "task": "workers.assistant_tasks.revert_due_steps",
        "schedule": 30.0,
    },
    # Daily insights: start each organisation's digest at its local time (AK10).
    "assistant-daily-insights": {
        "task": "workers.assistant_tasks.dispatch_daily_insights",
        "schedule": 900.0,
    },
    "audit-cache-ttls": {
        "task": "workers.cache_tasks.audit_cache_ttls",
        "schedule": 3600.0,
    },
    "sweep-stale-knowledge-conversions": {
        "task": "workers.knowledge_tasks.sweep_stale_conversions",
        "schedule": 60.0,
    },
    "fail-stale-voice-sessions": {
        "task": "workers.voice_tasks.fail_stale_voice_sessions",
        "schedule": 300.0,
    },
    # Home page demo: the server's own time limit, whatever the call does.
    "close-finished-demo-calls": {
        "task": "workers.public_demo_tasks.close_finished_demo_calls",
        "schedule": 15.0,
    },
    "delete-old-demo-texts": {
        "task": "workers.public_demo_tasks.delete_old_demo_texts",
        "schedule": 3600.0,
    },
    "expire-stale-offers": {
        "task": "workers.interaction_tasks.expire_stale_offers",
        "schedule": 10.0,
    },
    "alert-sla-breaches": {
        "task": "workers.interaction_tasks.alert_sla_breaches",
        "schedule": 15.0,
    },
    "sync-queue-live-activities": {
        "task": "workers.interaction_tasks.sync_queue_live_activities",
        "schedule": 15.0,
    },
    "close-orphaned-interventions": {
        "task": "workers.interaction_tasks.close_orphaned_interventions",
        "schedule": 60.0,
    },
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
    "diff-postcall-shadow": {
        "task": "workers.ai_tasks.diff_postcall_shadow",
        "schedule": 86400.0,
    },
    "purge-expired-notifications": {
        "task": "notifications.purge",
        "schedule": 86400.0,
    },
    # Tickets are sent as soon as they are saved; this picks up retries.
    "send-due-tickets": {
        "task": "workers.ticket_tasks.send_due_tickets",
        "schedule": 30.0,
    },
    "follow-help-desks": {
        "task": "workers.ticket_tasks.follow_help_desks",
        "schedule": 300.0,
    },
    "read-crm-people": {
        "task": "workers.connection_tasks.read_everyones_people",
        "schedule": 300.0,
    },
    "add-conversations-to-crms": {
        "task": "workers.connection_tasks.add_due_conversations",
        "schedule": 60.0,
    },
    "send-invitation-reminders": {
        "task": "reminders.invitations",
        "schedule": 86400.0,
    },
    "send-unpaid-invoice-reminders": {
        "task": "reminders.unpaid_invoices",
        "schedule": 86400.0,
    },
    "send-mfa-setup-nudges": {
        "task": "reminders.mfa_setup",
        "schedule": 86400.0,
    },
}

# Service-to-service credential for the LiveKit voice worker. In production
# this is replaced by workload identity / short-lived credentials rather than a
# single long-lived shared secret.
VOICE_WORKER_TOKEN = env.str("VOICE_WORKER_TOKEN", default="dev-voice-worker-token")
# Lifetime of session-bound worker credentials minted for the LiveKit worker.
VOICE_WORKER_TOKEN_TTL_SECONDS = env.int("VOICE_WORKER_TOKEN_TTL_SECONDS", default=900)

# Local platform (S02). Mockoon and Temporal are wired here; the tool proxy
# and workflow starter land in later sprints. Empty Svix values stay off the
# voice worker.
USE_ENTERPRISE_MOCK = env.bool("USE_ENTERPRISE_MOCK", default=False)
ENTERPRISE_MOCK_BASE_URL = env.str("ENTERPRISE_MOCK_BASE_URL", default="")
VAULT_FERNET_KEY = env.str("VAULT_FERNET_KEY", default="")
POSTHOG_API_KEY = env.str("POSTHOG_API_KEY", default="")
POSTHOG_HOST = env.str("POSTHOG_HOST", default="https://us.i.posthog.com")
JEV_ENABLED = env.bool("JEV_ENABLED", default=True)
JEV_CONFIDENCE_THRESHOLD = env.float("JEV_CONFIDENCE_THRESHOLD", default=0.7)
JEV_MODEL = env.str("JEV_MODEL", default="jev-latest")
TYPESAFE_API_KEY = env.str("TYPESAFE_API_KEY", default="")
TEMPORAL_ADDRESS = env.str("TEMPORAL_ADDRESS", default="localhost:7233")
TEMPORAL_NAMESPACE = env.str("TEMPORAL_NAMESPACE", default="default")
TEMPORAL_TASK_QUEUE = env.str("TEMPORAL_TASK_QUEUE", default="kora.health")
# Managed Temporal (e.g. Temporal Cloud): an API key, or an mTLS cert/key pair.
# Cert, key and CA accept inline PEM text or a file path. TEMPORAL_TLS left
# blank turns TLS on automatically when an API key or client cert is set.
TEMPORAL_API_KEY = env.str("TEMPORAL_API_KEY", default="")
_temporal_tls = env.str("TEMPORAL_TLS", default="").strip().lower()
TEMPORAL_TLS: bool | None = (
    None if not _temporal_tls else _temporal_tls in {"1", "true", "yes", "on"}
)
TEMPORAL_TLS_CLIENT_CERT = env.str("TEMPORAL_TLS_CLIENT_CERT", default="")
TEMPORAL_TLS_CLIENT_KEY = env.str("TEMPORAL_TLS_CLIENT_KEY", default="")
TEMPORAL_TLS_SERVER_ROOT_CA = env.str("TEMPORAL_TLS_SERVER_ROOT_CA", default="")
TEMPORAL_TLS_DOMAIN = env.str("TEMPORAL_TLS_DOMAIN", default="")
TEMPORAL_POSTCALL = env.str("TEMPORAL_POSTCALL", default="off")
TEMPORAL_JOBS_NOTIFY = env.str("TEMPORAL_JOBS_NOTIFY", default="celery")
TEMPORAL_HRA = env.str("TEMPORAL_HRA", default="temporal")
TEMPORAL_WORKFLOWS = env.str("TEMPORAL_WORKFLOWS", default="temporal")
HRA_LEDGER_BASE_URL = env.str("HRA_LEDGER_BASE_URL", default="")
HRA_RECONCILE_URL = env.str("HRA_RECONCILE_URL", default="")
NOTIFY_SMS_DAILY_CAP = env.int("NOTIFY_SMS_DAILY_CAP", default=1000)
TERMII_API_KEY = env.str("TERMII_API_KEY", default="")
TERMII_SENDER = env.str("TERMII_SENDER", default="Kora")
TWILIO_ACCOUNT_SID = env.str("TWILIO_ACCOUNT_SID", default="")
TWILIO_AUTH_TOKEN = env.str("TWILIO_AUTH_TOKEN", default="")
TWILIO_FROM = env.str("TWILIO_FROM", default="")
TWILIO_WHATSAPP_NUMBER = env.str("TWILIO_WHATSAPP_NUMBER", default="")

# ---------------------------------------------------------------------------
# Transactional messaging (apps.notifications.messaging)
# ---------------------------------------------------------------------------
# console logs messages instead of sending them; use it for local stacks.
EMAIL_PROVIDER = env.str("EMAIL_PROVIDER", default="mailersend")
# EMAIL_PROVIDER=smtp: any SMTP server (SES, Postmark, SendGrid, a local relay).
# Security is ssl (port 465), starttls (587) or none; port 0 picks the default.
# Provider endpoint overrides (blank = the provider's public URL): another
# region, a proxy, or a mock server.
RESEND_API_URL = env.str("RESEND_API_URL", default="")
MAILERSEND_API_URL = env.str("MAILERSEND_API_URL", default="")
ZEPTO_API_URL = env.str("ZEPTO_API_URL", default="")
TERMII_API_URL = env.str("TERMII_API_URL", default="")
META_GRAPH_BASE_URL = env.str(
    "META_GRAPH_BASE_URL", default="https://graph.facebook.com"
)
META_GRAPH_API_VERSION = env.str("META_GRAPH_API_VERSION", default="v21.0")
EMAIL_SMTP_HOST = env.str("EMAIL_SMTP_HOST", default="")
EMAIL_SMTP_PORT = env.int("EMAIL_SMTP_PORT", default=0)
EMAIL_SMTP_SECURITY = env.str("EMAIL_SMTP_SECURITY", default="starttls")
EMAIL_SMTP_USER = env.str("EMAIL_SMTP_USER", default="")
EMAIL_SMTP_PASSWORD = env.str("EMAIL_SMTP_PASSWORD", default="")
# Never send to reserved test domains (example.com, *.test, *.invalid …) through a
# real provider: Cypress and seed users live there. See messaging/email/guard.py.
EMAIL_SUPPRESS_RESERVED_DOMAINS = env.bool(
    "EMAIL_SUPPRESS_RESERVED_DOMAINS", default=True
)
# SMS/WhatsApp sandbox: when on, only allowlisted numbers reach a real provider. Off in
# production; development turns it on. See apps/notifications/messaging/phone_guard.py.
PHONE_SANDBOX = env.bool("PHONE_SANDBOX", default=False)
PHONE_SANDBOX_ALLOWLIST = env_list("PHONE_SANDBOX_ALLOWLIST", default=[])
SMS_PROVIDER = env.str("SMS_PROVIDER", default="auto")
WHATSAPP_PROVIDER = env.str("WHATSAPP_PROVIDER", default="auto")
PUSH_PROVIDER = env.str("PUSH_PROVIDER", default="auto")
DEFAULT_FROM_EMAIL = env.str("DEFAULT_FROM_EMAIL", default="info@teeketafrica.com")
# Public site leads (S34): each lead is emailed here. Unset: saved, not emailed.
SALES_LEADS_EMAIL = env.str("SALES_LEADS_EMAIL", default="blazingkrane@gmail.com")
# Lead submissions per IP per hour.
PUBLIC_LEAD_RATE_LIMIT = env.int("PUBLIC_LEAD_RATE_LIMIT", default=5)
# How many of our own proxies (load balancer, CDN) sit in front of the API. The
# caller's address is then read from X-Forwarded-For; 0 ignores that header.
TRUSTED_PROXY_COUNT = env.int("TRUSTED_PROXY_COUNT", default=0)
DEFAULT_FROM_NAME = env.str("DEFAULT_FROM_NAME", default="Kora CX")
DEFAULT_REPLY_TO_EMAIL = env.str("DEFAULT_REPLY_TO_EMAIL", default="")
ZEPTO_API_KEY = env.str("ZEPTO_API_KEY", default="")
MAILERSEND_API_KEY = env.str("MAILERSEND_API_KEY", default="")
RESEND_API_KEY = env.str("RESEND_API_KEY", default="")
EMAIL_PASSWORD = env.str("EMAIL_PASSWORD", default="")
FCM_JSON_STR = env.str("FCM_JSON_STR", default="")
# APNs VoIP pushes ring iPhones for voice offers (M08). Without them, iPhones get
# a time-sensitive notification instead of a real call.
APNS_AUTH_KEY = env.str("APNS_AUTH_KEY", default="")  # contents of the .p8 file
APNS_KEY_ID = env.str("APNS_KEY_ID", default="")
APNS_TEAM_ID = env.str("APNS_TEAM_ID", default="")
FRONTEND_URL = env.str("FRONTEND_URL", default="http://localhost:3000")
BRAND_LOGO_URL = env.str("BRAND_LOGO_URL", default="")
MESSAGING_MAX_RETRIES = env.int("MESSAGING_MAX_RETRIES", default=5)

OTP_TTL_SECONDS = env.int("OTP_TTL_SECONDS", default=600)
OTP_MAX_ATTEMPTS = env.int("OTP_MAX_ATTEMPTS", default=5)
OTP_REQUEST_LIMIT = env.int("OTP_REQUEST_LIMIT", default=5)
OTP_REQUEST_WINDOW_SECONDS = env.int("OTP_REQUEST_WINDOW_SECONDS", default=900)
OTP_RESEND_COOLDOWN_SECONDS = env.int("OTP_RESEND_COOLDOWN_SECONDS", default=30)
PASSWORD_RESET_TTL_SECONDS = env.int("PASSWORD_RESET_TTL_SECONDS", default=1800)
AUTH_MFA_ATTEMPT_LIMIT = env.int("AUTH_MFA_ATTEMPT_LIMIT", default=10)
AUTH_MFA_ATTEMPT_WINDOW_SECONDS = env.int(
    "AUTH_MFA_ATTEMPT_WINDOW_SECONDS", default=900
)
# Wrong passwords allowed per window: for one account from one address, for one
# account from anywhere, and from one address on any account.
AUTH_LOGIN_ATTEMPT_LIMIT = env.int("AUTH_LOGIN_ATTEMPT_LIMIT", default=10)
AUTH_LOGIN_ACCOUNT_LIMIT = env.int("AUTH_LOGIN_ACCOUNT_LIMIT", default=50)
AUTH_LOGIN_IP_LIMIT = env.int("AUTH_LOGIN_IP_LIMIT", default=100)
AUTH_LOGIN_ATTEMPT_WINDOW_SECONDS = env.int(
    "AUTH_LOGIN_ATTEMPT_WINDOW_SECONDS", default=900
)
# Email checks and sign-ups allowed from one address in the same window.
AUTH_SIGNUP_ATTEMPT_LIMIT = env.int("AUTH_SIGNUP_ATTEMPT_LIMIT", default=30)
AUTH_MFA_ISSUER = env.str("AUTH_MFA_ISSUER", default="Kora CX")
AUTH_MFA_PROMPT_SNOOZE_OPTIONS_DAYS = [
    int(value)
    for value in env_list(
        "AUTH_MFA_PROMPT_SNOOZE_OPTIONS_DAYS", default=["1", "3", "7", "14"]
    )
]
WEBAUTHN_RP_ID = env.str("WEBAUTHN_RP_ID", default="localhost")
WEBAUTHN_RP_NAME = env.str("WEBAUTHN_RP_NAME", default="Kora CX")
WEBAUTHN_ORIGINS = env_list("WEBAUTHN_ORIGINS", default=["http://localhost:3000"])
INVITATION_TTL_DAYS = env.int("INVITATION_TTL_DAYS", default=7)
BILLING_LOW_BALANCE_THRESHOLD = env.int("BILLING_LOW_BALANCE_THRESHOLD", default=100)
# Our MCP server (apps/mcp_server), which AI apps such as Claude connect to.
# Its public address, without /mcp. Sign-ins may only return here.
MCP_PUBLIC_URL = env.str("MCP_PUBLIC_URL", default="http://localhost:8765")
# How it reaches this API, when that differs from the public address.
MCP_KORA_API_URL = env.str("MCP_KORA_API_URL", default=PUBLIC_API_BASE_URL)
# Shared by the API and the MCP server. Blank: no AI app can sign in.
MCP_CLIENT_SECRET = env.str("MCP_CLIENT_SECRET", default="")
# The MCP server's own keys: one signs the tokens AI apps hold, the other
# encrypts what it keeps in Redis. Changing either disconnects every app.
MCP_SIGNING_KEY = env.str("MCP_SIGNING_KEY", default="")
MCP_STORAGE_KEY = env.str("MCP_STORAGE_KEY", default="")
# Requests a minute for each person, across all their apps.
MCP_RATE_LIMIT = env.int("MCP_RATE_LIMIT", default=60)
TEMPORAL_WORKER_TOKEN = env.str(
    "TEMPORAL_WORKER_TOKEN", default="dev-temporal-worker-token"
)
LANGSMITH_TRACING = env.bool("LANGSMITH_TRACING", default=False)
LANGSMITH_API_KEY = env.str("LANGSMITH_API_KEY", default="")
LANGSMITH_PROJECT = env.str("LANGSMITH_PROJECT", default="koracx-postcall")
LANGSMITH_ENDPOINT = env.str(
    "LANGSMITH_ENDPOINT", default="https://api.smith.langchain.com"
)
# Outbound customer webhooks provider (apps/developer/providers).
WEBHOOK_PROVIDER = env.str("WEBHOOK_PROVIDER", default="svix")
SVIX_AUTH_TOKEN = env.str("SVIX_AUTH_TOKEN", default="")
SVIX_OPERATIONAL_WEBHOOK_SECRET = env.str("SVIX_OPERATIONAL_WEBHOOK_SECRET", default="")
# Optional: set for a regional or self-hosted Svix. Empty derives from the token.
SVIX_SERVER_URL = env.str("SVIX_SERVER_URL", default="")
# Public API (API key) rate limit: fixed window per key.
PUBLIC_API_RATE_LIMIT = env.int("PUBLIC_API_RATE_LIMIT", default=600)
PUBLIC_API_RATE_WINDOW_SECONDS = env.int("PUBLIC_API_RATE_WINDOW_SECONDS", default=60)
LIVEKIT_URL = env.str("LIVEKIT_URL", default="")
LIVEKIT_PUBLIC_URL = env.str("LIVEKIT_PUBLIC_URL", default="ws://127.0.0.1:7880")
# Lifetime of a browser join token (desk, listen-in, test call).
LIVEKIT_ROOM_TOKEN_TTL_SECONDS = env.int("LIVEKIT_ROOM_TOKEN_TTL_SECONDS", default=3600)
# Source ranges of Twilio's SIP signalling, from
# https://www.twilio.com/docs/sip-trunking/ip-addresses (read 26 November 2026).
# Trunks created by "Connect Twilio" accept calls from these only.
TWILIO_SIP_SIGNALLING_CIDRS = env_list(
    "TWILIO_SIP_SIGNALLING_CIDRS",
    default=[
        "54.172.60.0/30",  # North America Virginia
        "54.244.51.0/30",  # North America Oregon
        "54.171.127.192/30",  # Europe Ireland
        "35.156.191.128/30",  # Europe Frankfurt
        "54.65.63.192/30",  # Asia-Pacific Tokyo
        "54.169.127.128/30",  # Asia-Pacific Singapore
        "54.252.254.64/30",  # Asia-Pacific Sydney
        "177.71.206.192/30",  # South America Sao Paulo
    ],
)
# S3 endpoint LiveKit Cloud egress can reach. Empty means calls on the Cloud
# plane are not recorded.
RECORDINGS_CLOUD_S3_ENDPOINT = env.str("RECORDINGS_CLOUD_S3_ENDPOINT", default="")
RECORDINGS_BUCKET = env.str("RECORDINGS_BUCKET", default="recordings")
# Pre-recorded Ask Kora voice clips (AK22). Empty means the recordings bucket.
ASSISTANT_VOICE_BUCKET = (
    env.str("ASSISTANT_VOICE_BUCKET", default="") or RECORDINGS_BUCKET
)
TELEPHONY_WEBHOOK_IDEMPOTENCY_TTL_SECONDS = env.int(
    "TELEPHONY_WEBHOOK_IDEMPOTENCY_TTL_SECONDS", default=86400
)
AWS_S3_ENDPOINT_URL = env.str("AWS_S3_ENDPOINT_URL", default="")
# Browser-facing MinIO/S3 URL for presigned playback (defaults to internal endpoint).
AWS_S3_PUBLIC_ENDPOINT_URL = env.str("AWS_S3_PUBLIC_ENDPOINT_URL", default="")
AWS_ACCESS_KEY_ID = env.str("AWS_ACCESS_KEY_ID", default="")
AWS_SECRET_ACCESS_KEY = env.str("AWS_SECRET_ACCESS_KEY", default="")
# Region the S3-compatible store signs with. MinIO accepts anything; AWS, Neon,
# R2 ("auto") and others reject requests signed for the wrong region.
AWS_S3_REGION_NAME = env.str(
    "AWS_S3_REGION_NAME", default=env.str("AWS_DEFAULT_REGION", default="us-east-1")
)
# "path" (MinIO, most self-hosted stores) or "virtual" (AWS S3 and most managed).
AWS_S3_ADDRESSING_STYLE = env.str("AWS_S3_ADDRESSING_STYLE", default="path")
RECORDINGS_RETENTION_DAYS = env.int("RECORDINGS_RETENTION_DAYS", default=90)
# Pydantic Logfire — traces/logs/metrics. Export only when a write token (or
# local .logfire credential) is present unless LOGFIRE_SEND_TO_LOGFIRE overrides.
LOGFIRE_TOKEN = env.str("LOGFIRE_TOKEN", default="")
LOGFIRE_ENABLED = env.bool("LOGFIRE_ENABLED", default=True)
LOGFIRE_SEND_TO_LOGFIRE = env.str("LOGFIRE_SEND_TO_LOGFIRE", default="if-token-present")
LOGFIRE_SERVICE_NAME = env.str("LOGFIRE_SERVICE_NAME", default="huzzy-cx-api")
LOGFIRE_CELERY_SERVICE_NAME = env.str(
    "LOGFIRE_CELERY_SERVICE_NAME", default="huzzy-cx-celery"
)
LOGFIRE_SERVICE_VERSION = env.str("LOGFIRE_SERVICE_VERSION", default="0.1.0")
# Empty → resolved at configure time from DEBUG (dev vs prod settings modules).
LOGFIRE_ENVIRONMENT = env.str("LOGFIRE_ENVIRONMENT", default="")
# EU cloud: https://logfire-eu.pydantic.dev — leave empty to use SDK default (US).
LOGFIRE_BASE_URL = env.str("LOGFIRE_BASE_URL", default="")
LOGFIRE_SYSTEM_METRICS = env.bool("LOGFIRE_SYSTEM_METRICS", default=True)

# Presence leases expire so an abandoned browser cannot leave an agent
# available forever.
AGENT_PRESENCE_TTL_SECONDS = env.int("AGENT_PRESENCE_TTL_SECONDS", default=60)
# A phone that is Available with a working push token keeps the agent routable
# this long after its last foreground heartbeat: a backgrounded app can't
# heartbeat, and offers reach it by push (MOB-BE-40, M06 §11).
MOBILE_PRESENCE_TTL_SECONDS = env.int("MOBILE_PRESENCE_TTL_SECONDS", default=1800)
# A phone that drops mid-call can rejoin for this long before re-queueing (M07).
CALL_REJOIN_GRACE_SECONDS = env.int("CALL_REJOIN_GRACE_SECONDS", default=30)
# A voice offer whose phones haven't shown the ring by now goes to the next agent (M08).
RING_ACK_SECONDS = env.int("RING_ACK_SECONDS", default=8)

# ---------------------------------------------------------------------------
# Django Control Room — access + optional MCP agent endpoint
# Mutating scopes require a superuser. Read scopes stay open to any staff.
# Agent scopes require membership in the Django group ``agents``.
# MCP is off unless DCR_MCP_ENABLED=true; create staff user mcp-agent (not
# superuser) in group ``agents`` and set DCR_MCP_TOKEN before enabling.
# ---------------------------------------------------------------------------
DJ_CONTROL_ROOM_SETTINGS = {
    "MCP_ENABLED": env.bool("DCR_MCP_ENABLED", default=False),
    "MCP_TOKEN": env.str("DCR_MCP_TOKEN", default=""),
    "MCP_USERNAME": env.str("DCR_MCP_USERNAME", default="mcp-agent"),
}

_DCR_SUPERUSER_SCOPE = {"REQUIRE_SUPERUSER": True}
_DCR_AGENTS_SCOPE = {"ALLOWED_GROUPS": ["agents"]}

# Panel pages are rendered with Unfold components (backoffice/control_room), so
# DCR's own design-system stylesheet stays off for the project panels.
DCR_ORG_CONSOLE_SETTINGS = {
    "LOAD_DEFAULT_CSS": False,
    "SCOPE_PERMISSIONS": {
        "agent_org_lookup": _DCR_AGENTS_SCOPE,
        "agent_interaction_lookup": _DCR_AGENTS_SCOPE,
    },
}

DCR_BILLING_OPS_SETTINGS = {
    "LOAD_DEFAULT_CSS": False,
    "SCOPE_PERMISSIONS": {
        # Finance/ops mutations — superuser only
        "provider_log_retry": _DCR_SUPERUSER_SCOPE,
        "billing_provision": _DCR_SUPERUSER_SCOPE,
        "agent_billing_summary": _DCR_AGENTS_SCOPE,
    },
}

DCR_TELEPHONY_OPS_SETTINGS = {
    "LOAD_DEFAULT_CSS": False,
    "SCOPE_PERMISSIONS": {
        "agent_telephony_summary": _DCR_AGENTS_SCOPE,
    },
}

DCR_PLATFORM_HEALTH_SETTINGS = {
    "LOAD_DEFAULT_CSS": False,
    "SCOPE_PERMISSIONS": {
        "outbox_redrive": _DCR_SUPERUSER_SCOPE,
        "agent_health_summary": _DCR_AGENTS_SCOPE,
    },
}

DCR_INTEGRATIONS_OPS_SETTINGS = {
    "LOAD_DEFAULT_CSS": False,
    "SCOPE_PERMISSIONS": {
        "source_rediscover": _DCR_SUPERUSER_SCOPE,
        "agent_integrations_summary": _DCR_AGENTS_SCOPE,
    },
}

# Official panels: block key create/edit; flush/delete share read scopes upstream.
DJ_CACHE_PANEL_SETTINGS = {
    "SCOPE_PERMISSIONS": {
        "key_add": _DCR_SUPERUSER_SCOPE,
    },
}
DJ_REDIS_PANEL_SETTINGS = {
    "SCOPE_PERMISSIONS": {
        "key_add": _DCR_SUPERUSER_SCOPE,
    },
}

# ---------------------------------------------------------------------------
# Backoffice (django-unfold admin)
# ---------------------------------------------------------------------------
# Badge shown in the admin header: production, staging, development or empty.
ADMIN_ENVIRONMENT = env.str("ADMIN_ENVIRONMENT", default="") or LOGFIRE_ENVIRONMENT
BACKOFFICE_CACHE_TTL_SECONDS = env.int("BACKOFFICE_CACHE_TTL_SECONDS", default=900)

from backoffice.unfold_settings import UNFOLD  # noqa: E402, F401

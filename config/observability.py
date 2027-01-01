"""Pydantic Logfire bootstrap for API and Celery processes.

Call :func:`configure_observability` once per process, before request/task
handling. Safe when credentials are missing: export stays off unless a write
token (or local ``.logfire`` credential) is present.
"""

import logging
from typing import Literal

_configured = False

ServiceRole = Literal["api", "celery"]


def configure_observability(*, role: ServiceRole = "api", force: bool = False) -> bool:
    """Configure Logfire and install instrumentors. Idempotent per process.

    Pass ``force=True`` from Celery ``worker_process_init`` so prefork workers
    re-bind exporters after fork.
    """

    global _configured

    if _configured and not force:
        return True

    from django.conf import settings

    if not getattr(settings, "LOGFIRE_ENABLED", True):
        return False

    import logfire

    from config.tracing_fixes import close_spans_for_cancelled_requests

    service_name = getattr(settings, "LOGFIRE_SERVICE_NAME", "huzzy-cx-api")

    if role == "celery":
        service_name = getattr(
            settings, "LOGFIRE_CELERY_SERVICE_NAME", "huzzy-cx-celery"
        )

    send_to_logfire = getattr(settings, "LOGFIRE_SEND_TO_LOGFIRE", "if-token-present")
    if isinstance(send_to_logfire, str) and send_to_logfire.lower() in {
        "true",
        "false",
    }:
        send_to_logfire = send_to_logfire.lower() == "true"

    environment = getattr(settings, "LOGFIRE_ENVIRONMENT", "") or (
        "development" if settings.DEBUG else "production"
    )

    configure_kwargs: dict = {
        "service_name": service_name,
        "service_version": getattr(settings, "LOGFIRE_SERVICE_VERSION", None),
        "environment": environment,
        "send_to_logfire": send_to_logfire,
    }

    token = getattr(settings, "LOGFIRE_TOKEN", "") or None
    if token:
        configure_kwargs["token"] = token

    base_url = getattr(settings, "LOGFIRE_BASE_URL", "") or None
    if base_url:
        configure_kwargs["advanced"] = logfire.AdvancedOptions(base_url=base_url)

    # Drop None values so Logfire can apply its own defaults / env fallbacks.
    logfire.configure(**{k: v for k, v in configure_kwargs.items() if v is not None})

    # After Celery prefork, only re-bind configure(); instrumentors stay once.
    if _configured and force:
        return True

    logfire.instrument_django()
    close_spans_for_cancelled_requests()
    # logfire.instrument_psycopg()
    # logfire.instrument_redis()
    # logfire.instrument_httpx()
    logfire.instrument_celery()

    if getattr(settings, "LOGFIRE_SYSTEM_METRICS", True):
        try:
            logfire.instrument_system_metrics()
        except Exception:  # noqa: BLE001 — host metrics are best-effort
            logging.getLogger(__name__).warning(
                "Logfire system metrics instrumentation skipped",
                exc_info=True,
            )

    root = logging.getLogger()
    if not any(
        isinstance(handler, logfire.LogfireLoggingHandler) for handler in root.handlers
    ):
        root.addHandler(logfire.LogfireLoggingHandler())
        if root.level == logging.NOTSET or root.level > logging.INFO:
            root.setLevel(logging.INFO)

    _configured = True
    return True

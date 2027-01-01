"""Outbox and optional PostHog events. Payloads never include secrets."""

import logging
import uuid
from dataclasses import dataclass
from typing import Any

import httpx
from django.conf import settings

from apps.common.db import release_db_connection
from apps.common.middleware import current_correlation_id
from apps.common.outbox import write_outbox_event

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ProductEvent:
    name: str
    properties: dict[str, Any]


def emit(
    *,
    organisation,
    aggregate_type: str,
    aggregate_id,
    event_type: str,
    payload: dict[str, Any],
    product_event: str | None = None,
) -> ProductEvent | None:
    """Write the outbox row. Await ``capture_product`` with the result after commit."""

    write_outbox_event(
        organisation=organisation,
        aggregate_type=aggregate_type,
        aggregate_id=aggregate_id,
        event_type=event_type,
        payload=payload,
    )

    if not product_event:
        return None

    return ProductEvent(
        name=product_event,
        properties={"organisation_id": str(organisation.id), **payload},
    )


async def capture_product(event: ProductEvent | None) -> None:
    if event is not None:
        await _capture(event.name, event.properties)


def log_invocation(
    *,
    organisation_id,
    source_type: str,
    tool_name: str,
    customer_verified: bool,
    latency_ms: float,
    status: str,
) -> None:
    logger.info(
        "tool_invocation organisation=%s source_type=%s tool=%s "
        "customer_verified=%s latency_ms=%.1f status=%s correlation_id=%s",
        organisation_id,
        source_type,
        tool_name,
        customer_verified,
        latency_ms,
        status,
        current_correlation_id(),
    )


def log_source_failure(*, source_id, error_class: str) -> None:
    logger.info(
        "integration_source_failure source_id=%s error_class=%s correlation_id=%s",
        source_id,
        error_class,
        current_correlation_id(),
    )


_PRIVATE_KEYS = {
    "email",
    "name",
    "phone",
    "message",
    "content",
    "transcript",
    "summary",
    "executive_summary",
    "memory_topic",
    "memory_note",
    "password",
    "secret",
    "token",
    "authorization",
}


async def capture_event(event: str, properties: dict[str, Any]) -> None:
    """Product capture that drops transcript and contact fields."""

    safe = {
        key: value
        for key, value in properties.items()
        if str(key).lower() not in _PRIVATE_KEYS
    }
    await _capture(event, safe)


async def record_langsmith_run(*, name: str, metadata: dict[str, Any]) -> None:
    """One post-call run when LangSmith is configured. Never raises."""

    if not getattr(settings, "LANGSMITH_TRACING", False):
        return

    api_key = getattr(settings, "LANGSMITH_API_KEY", "") or ""
    if not api_key:
        return

    project = getattr(settings, "LANGSMITH_PROJECT", "") or "koracx-postcall"
    host = (
        getattr(settings, "LANGSMITH_ENDPOINT", "") or "https://api.smith.langchain.com"
    ).rstrip("/")

    from django.utils import timezone

    now = timezone.now().isoformat()

    safe = {
        key: value
        for key, value in metadata.items()
        if str(key).lower() not in _PRIVATE_KEYS
    }

    body = {
        "id": str(uuid.uuid4()),
        "name": name,
        "run_type": "chain",
        "start_time": now,
        "end_time": now,
        "session_name": project,
        "inputs": {"stage": safe.get("stage", name)},
        "outputs": {
            "model": safe.get("model", ""),
            "token_total": safe.get("token_total", 0),
        },
        "extra": {"metadata": safe},
    }

    try:
        await release_db_connection()
        async with httpx.AsyncClient(timeout=1.0) as client:
            await client.post(
                f"{host}/api/v1/runs",
                headers={"x-api-key": api_key},
                json=body,
            )
    except httpx.HTTPError:
        logger.info("langsmith_run_failed name=%s", name)


async def _capture(event: str, properties: dict[str, Any]) -> None:
    api_key = getattr(settings, "POSTHOG_API_KEY", "") or ""
    if not api_key:
        return

    host = (getattr(settings, "POSTHOG_HOST", "") or "").rstrip("/")
    if not host:
        return

    try:
        await release_db_connection()
        async with httpx.AsyncClient(timeout=1.0) as client:
            await client.post(
                f"{host}/capture/",
                json={
                    "api_key": api_key,
                    "event": event,
                    "distinct_id": properties.get("organisation_id", "kora"),
                    "properties": properties,
                },
            )
    except httpx.HTTPError:
        logger.info("posthog_capture_failed event=%s", event)

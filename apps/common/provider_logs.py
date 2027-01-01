"""Helpers for ProviderLog lifecycle (create → process → resolve)."""

import logging
from typing import Any
from uuid import UUID

from apps.common.models import ProviderLog

logger = logging.getLogger(__name__)


async def create_provider_log(
    *,
    provider: str,
    data: dict[str, Any] | None,
    kind: str = "",
) -> ProviderLog:
    return await ProviderLog.objects.acreate(
        provider=provider,
        kind=kind or _infer_kind(data),
        data=data,
    )


def _infer_kind(data: dict[str, Any] | None) -> str:
    if not data:
        return ""
    return str(
        data.get("event") or data.get("webhook_type") or data.get("event_type") or ""
    )


async def resolve_provider_log(
    provider_log_id: str | UUID | None,
    *,
    result: dict[str, Any] | None = None,
    exception: BaseException | str | None = None,
) -> None:
    """Record how handling a provider's webhook went.

    With an exception the log stays unresolved, which is how staff find webhooks to
    retry.
    """

    if not provider_log_id:
        return

    log = await ProviderLog.objects.filter(pk=provider_log_id).afirst()
    if log is None:
        logger.warning("ProviderLog %s not found when resolving", provider_log_id)
        return

    if exception is not None:
        log.exception = str(exception)
        log.resolved = False

        if result is not None:
            payload = log.data if isinstance(log.data, dict) else {}
            merged: dict = {**payload, "processing_result": result}
            log.data = merged  # pyright: ignore[reportAttributeAccessIssue]

        await log.asave(update_fields=["exception", "resolved", "data", "updated_at"])
        return

    log.resolved = True
    log.exception = ""

    if result is not None:
        payload = log.data if isinstance(log.data, dict) else {}
        merged: dict = {**payload, "processing_result": result}
        log.data = merged  # pyright: ignore[reportAttributeAccessIssue]
        await log.asave(update_fields=["resolved", "exception", "data", "updated_at"])
    else:
        await log.asave(update_fields=["resolved", "exception", "updated_at"])

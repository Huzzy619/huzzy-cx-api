"""Record what each AI job used, so its cost can be seen.

Wrap the model calls of a job:

    async with ai_job("quality_grading", organisation_id=organisation_id):
        reply = await model.ainvoke(messages)

See the totals with ``python manage.py ai_costs``.
"""

import contextlib
import logging
from collections.abc import AsyncIterator, Mapping
from typing import Any

from apps.ai_core.prices import cost_usd
from apps.common.db import release_db_connection

logger = logging.getLogger(__name__)


def cached_tokens(usage: Mapping[str, Any]) -> int:
    details = usage.get("input_token_details") or {}
    return int(details.get("cache_read") or 0)


def cache_write_tokens(usage: Mapping[str, Any]) -> int:
    """Tokens stored in the cache. Claude reports them by how long they stay."""

    details = usage.get("input_token_details") or {}
    by_duration = sum(
        int(details.get(key) or 0)
        for key in ("ephemeral_5m_input_tokens", "ephemeral_1h_input_tokens")
    )
    return by_duration or int(details.get("cache_creation") or 0)


def total_tokens(usage_by_model: Mapping[str, Mapping[str, Any]]) -> int:
    return sum(int(usage.get("total_tokens") or 0) for usage in usage_by_model.values())


async def record(
    job: str,
    usage_by_model: Mapping[str, Mapping[str, Any]],
    *,
    organisation_id: Any = None,
) -> None:
    """Save a job's usage. A failure is logged, never raised: the work is done."""

    if not usage_by_model:
        return
    try:
        # Imported here: this module is used before the app registry is ready.
        from apps.ai_core.models import AiUsage
        from apps.ai_core.repositories.usage import ai_usage_repository

        rows = []
        for model, usage in usage_by_model.items():
            counts = {
                "input_tokens": int(usage.get("input_tokens") or 0),
                "output_tokens": int(usage.get("output_tokens") or 0),
                "cached_tokens": cached_tokens(usage),
                "cache_write_tokens": cache_write_tokens(usage),
            }
            rows.append(
                AiUsage(
                    organisation_id=organisation_id or None,
                    job=job,
                    model=model[:80],
                    cost_usd=cost_usd(model, **counts),
                    **counts,
                )
            )

        await ai_usage_repository.add_all(rows)
        await release_db_connection()
    except Exception:
        logger.warning("Could not record AI usage for %s", job, exc_info=True)


@contextlib.asynccontextmanager
async def ai_job(
    job: str, *, organisation_id: Any = None
) -> AsyncIterator[Mapping[str, Mapping[str, Any]]]:
    """Record what the LangChain calls inside the block use. Gives that usage by
    model, for a job that keeps its own count. Also works as a decorator."""

    from langchain_core.callbacks import get_usage_metadata_callback

    with get_usage_metadata_callback() as usage:
        try:
            yield usage.usage_metadata
        finally:
            await record(job, usage.usage_metadata, organisation_id=organisation_id)

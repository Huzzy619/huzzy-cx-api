"""The effect ledger write tools share (``AssistantEffect``).

A tool whose change has no key of its own records its outcome here after
making the change, and its ``observe`` reads it back. Together with the plan
engine's rule (observe before running again) a step is not repeated.
"""

from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from django.utils import timezone

from apps.assistant.models import AssistantEffect
from apps.assistant.tools.spec import ToolContext


async def recorded(ctx: ToolContext, key: str) -> dict[str, Any] | None:
    effect = await AssistantEffect.objects.filter(
        organisation_id=ctx.organisation_id, idempotency_key=key
    ).afirst()
    return effect.result if effect else None


async def record(
    ctx: ToolContext, key: str, tool: str, result: dict[str, Any]
) -> dict[str, Any]:
    effect, _created = await AssistantEffect.objects.aget_or_create(
        idempotency_key=key,
        defaults={
            "organisation_id": ctx.organisation_id,
            "tool_name": tool,
            "result": result,
        },
    )
    return effect.result


def local_time(ctx: ToolContext, at: datetime) -> str:
    """15:00 today, 09:30 tomorrow, or 15:00 Mon 21 Dec, in the user's zone."""

    local = at.astimezone(ZoneInfo(ctx.timezone or "UTC"))
    today = timezone.now().astimezone(local.tzinfo).date()
    if local.date() == today:
        return f"{local:%H:%M} today"
    if (local.date() - today).days == 1:
        return f"{local:%H:%M} tomorrow"

    return f"{local:%H:%M} {local:%a %d %b}"


def check_until(until: datetime | None) -> None:
    """An end time must be ahead, and within a week."""

    from apps.assistant.tools.spec import StepBlocked

    if until is None:
        return

    now = timezone.now()
    if until <= now:
        raise StepBlocked("That end time has passed. Pick a time in the future.")
    if (until - now).days >= 7:
        raise StepBlocked("A change can last at most a week.")

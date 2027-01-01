"""Building agents and workflows while the person watches (AK13).

When a plan step starts building, Kora tells the user's open tabs to show the
page it is building on (``assistant.building``). Each piece it adds is saved
as the draft and announced (``workflow.draft.updated`` and
``voice_agent.draft.updated``), so the page redraws it. A short pause between
pieces lets the person see it come together.

Nothing here publishes: a person publishes from the page.
"""

import asyncio
import logging
from collections import deque
from typing import Any

from django.conf import settings

logger = logging.getLogger(__name__)

BUILDING_FRAME = "assistant.building"
WORKFLOW_FRAME = "workflow.draft.updated"
VOICE_AGENT_FRAME = "voice_agent.draft.updated"

# The canvas grid the designer's templates use.
COLUMN = 255
ROW = 120
MARGIN = 80


async def _send(ctx, frame: str, payload: dict[str, Any]) -> None:
    from apps.routing.screen_pop import publish_workspace_frame

    try:
        await publish_workspace_frame(
            organisation_id=ctx.organisation_id,
            frame=frame,
            payload=payload,
            user_id=ctx.user_id,
        )
    except Exception:  # noqa: BLE001 - the page still loads the saved draft
        logger.warning("building frame failed frame=%s", frame, exc_info=True)


async def show_building(ctx, *, kind: str, record_id: str, label: str, link: str):
    """Ask the user's open tabs to show the page Kora is building on."""

    await _send(
        ctx,
        BUILDING_FRAME,
        {"kind": kind, "id": record_id, "label": label, "link": link},
    )
    await pause(2)


async def workflow_changed(ctx, definition_id) -> None:
    await _send(ctx, WORKFLOW_FRAME, {"definition_id": str(definition_id)})
    await pause()


async def voice_agent_changed(ctx, voice_agent_id) -> None:
    await _send(ctx, VOICE_AGENT_FRAME, {"voice_agent_id": str(voice_agent_id)})
    await pause()


async def pause(beats: float = 1) -> None:
    seconds = float(getattr(settings, "ASSISTANT_BUILD_STEP_SECONDS", 0)) * beats
    if seconds > 0:
        await asyncio.sleep(seconds)


# Workflow documents -----------------------------------------------------------


def node(key: str, kind: str, label: str, config: dict[str, str], position) -> dict:
    return {
        "id": key,
        "type": "cx",
        "position": {"x": position[0], "y": position[1]},
        "data": {"kind": kind, "label": label, "config": config},
    }


def edge(source: str, target: str, label: str = "") -> dict:
    edge_id = f"{source}-{target}" + (f"-{label}" if label else "")
    return {"id": edge_id, "source": source, "target": target, "label": label}


def layout(keys: list[str], links: list[tuple[str, str]]) -> dict[str, tuple]:
    """Left to right: each step one column after the furthest step leading to
    it, and steps in the same column stacked in the order they were given.
    Steps nothing leads to start in the first column."""

    incoming = {key: 0 for key in keys}
    outgoing: dict[str, list[str]] = {key: [] for key in keys}
    for source, target in links:
        if source in outgoing and target in incoming:
            outgoing[source].append(target)
            incoming[target] += 1

    column = {key: 0 for key in keys}
    queue = deque(key for key in keys if incoming[key] == 0)
    seen = set()

    while queue:
        current = queue.popleft()
        seen.add(current)

        for target in outgoing[current]:
            column[target] = max(column[target], column[current] + 1)
            incoming[target] -= 1
            if incoming[target] == 0:
                queue.append(target)

    rows: dict[int, int] = {}
    positions = {}
    for key in keys:
        col = column[key] if key in seen else 0
        row = rows.get(col, 0)
        rows[col] = row + 1
        positions[key] = (MARGIN + col * COLUMN, MARGIN + row * ROW)

    return positions


def build_order(document: dict) -> list[dict]:
    """The document as a series of growing drafts: one step at a time, each
    with the connections whose two ends are both on the canvas."""

    drafts = []
    placed: list[dict] = []
    for item in document["nodes"]:
        placed.append(item)
        keys = {each["id"] for each in placed}
        drafts.append(
            {
                "schema_version": 1,
                "nodes": list(placed),
                "edges": [
                    each
                    for each in document["edges"]
                    if each["source"] in keys and each["target"] in keys
                ],
            }
        )

    return drafts

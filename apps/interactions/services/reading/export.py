"""Org-scoped interaction export (CSV / JSON)."""

import csv
import io
from datetime import datetime
from typing import Any

from django.db.models import QuerySet
from django.utils.dateparse import parse_datetime

from apps.interactions.models import Interaction


def _parse_bound(value: str | None) -> datetime | None:
    if not value:
        return None
    return parse_datetime(value) or None


def filtered_interactions(
    *,
    organisation_id,
    date_from: str | None = None,
    date_to: str | None = None,
    is_simulation: bool | None = None,
) -> QuerySet[Interaction]:
    qs = Interaction.objects.filter(organisation_id=organisation_id).order_by(
        "-created_at"
    )
    start = _parse_bound(date_from)
    end = _parse_bound(date_to)

    if start is not None:
        qs = qs.filter(created_at__gte=start)
    if end is not None:
        qs = qs.filter(created_at__lte=end)
    if is_simulation is not None:
        qs = qs.filter(is_simulation=is_simulation)

    # Sample rows never leave the workspace in an export (ACT-31).
    from apps.activation.sample import SAMPLE_Q

    qs = qs.exclude(SAMPLE_Q)

    return qs[:5000]


async def interaction_export_rows(
    qs: QuerySet[Interaction],
) -> list[dict[str, Any]]:
    """Rows for the CSV export. Agent versions are loaded in one query for all rows."""

    from apps.voice_agents.models import VoiceSession

    interactions = [row async for row in qs]
    interaction_ids = [row.id for row in interactions]
    version_by_interaction: dict = {}

    if interaction_ids:
        async for session in VoiceSession.objects.filter(
            interaction_id__in=interaction_ids
        ).only("interaction_id", "voice_agent_version_id"):
            version_by_interaction[session.interaction_id] = (
                session.voice_agent_version_id
            )

    rows: list[dict[str, Any]] = []
    for row in interactions:
        duration = None

        if row.started_at and row.ended_at:
            duration = int((row.ended_at - row.started_at).total_seconds())

        version_id = version_by_interaction.get(row.id)
        rows.append(
            {
                "id": str(row.id),
                "channel": row.channel,
                "status": row.status,
                "is_simulation": row.is_simulation,
                "disposition_code": row.disposition_code or "",
                "duration_seconds": duration,
                "started_at": row.started_at.isoformat() if row.started_at else "",
                "ended_at": row.ended_at.isoformat() if row.ended_at else "",
                "voice_agent_version_id": str(version_id) if version_id else "",
            }
        )

    return rows


def export_csv(rows: list[dict[str, Any]]) -> str:
    buffer = io.StringIO()

    fieldnames = [
        "id",
        "channel",
        "status",
        "is_simulation",
        "disposition_code",
        "duration_seconds",
        "started_at",
        "ended_at",
        "voice_agent_version_id",
    ]

    writer = csv.DictWriter(buffer, fieldnames=fieldnames)
    writer.writeheader()

    for row in rows:
        writer.writerow(row)

    return buffer.getvalue()

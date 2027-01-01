"""The headline figures split by one dimension (ASK-CI-20).

Each group's figures come from ``metrics.figures``, the function behind
``metrics.summary``, so a split uses the same definitions as Reports and
the groups add up to the total.
"""

from collections import defaultdict
from datetime import datetime
from enum import StrEnum
from zoneinfo import ZoneInfo

from apps.interactions.analytics import metrics
from apps.interactions.analytics.reasons import LABELS, classify_reason
from apps.interactions.cache import cached_metric
from apps.interactions.models import InteractionSummary
from apps.interactions.origin import DIRECT_CALL, is_direct_call

NONE = "none"  # the group for rows without a value


class GroupBy(StrEnum):
    CHANNEL = "channel"
    OUTCOME = "outcome"
    QUEUE = "queue"
    VOICE_AGENT = "voice_agent"
    VOICE_AGENT_VERSION = "voice_agent_version"
    ESCALATION_REASON = "escalation_reason"
    ISSUE_CATEGORY = "issue_category"
    PRIMARY_INTENT = "primary_intent"
    SENTIMENT = "sentiment"  # AI-judged, from the deep summary
    HOUR = "hour"
    DAY = "day"


# Groups in time order instead of largest first.
TIME_ORDERED = {GroupBy.HOUR, GroupBy.DAY}


def _outcome(row, escalated: set) -> str:
    if row.id in escalated:
        return "escalated"
    if row.status not in metrics.FINISHED:
        return "in_progress"
    if is_direct_call(row):
        return DIRECT_CALL

    return metrics.ai_outcome(row, False) or "unresolved"


async def _queue_names(rows) -> dict[str, str]:
    from apps.contact_centres.models import Queue

    ids = {row.queue_id for row in rows if row.queue_id}
    return {
        str(pk): name
        async for pk, name in Queue.objects.filter(id__in=ids).values_list("id", "name")
    }


async def _versions(rows) -> dict:
    """Interaction id -> (agent id, agent name, version id, version number)."""

    from apps.voice_agents.models import VoiceSession

    found: dict = {}
    async for session in (
        VoiceSession.objects.filter(interaction_id__in=[row.id for row in rows])
        .exclude(voice_agent_version=None)
        .select_related("voice_agent_version__voice_agent")
        .order_by("started_at")
    ):
        version = session.voice_agent_version
        if version is None:
            continue

        found.setdefault(
            session.interaction_id,
            (
                str(version.voice_agent_id),
                version.voice_agent.name,
                str(version.id),
                version.version,
            ),
        )

    return found


async def _summaries(rows) -> dict:
    """Interaction id -> its latest summary's topic fields."""

    found: dict = {}
    async for interaction_id, category, intent, outcome in (
        InteractionSummary.objects.filter(interaction_id__in=[row.id for row in rows])
        .order_by("interaction_id", "-version")
        .values_list(
            "interaction_id", "issue_category", "primary_intent", "structured_outcome"
        )
    ):
        if interaction_id in found:
            continue

        deep = (outcome or {}).get("deep") or {}
        found[interaction_id] = {
            "issue_category": category or None,
            "primary_intent": intent or None,
            "sentiment": deep.get("customer_sentiment"),
        }

    return found


async def _reasons(rows, escalated: set) -> dict:
    """The handover reason for each escalated row.

    Older rows have none saved, so it is read from the agent's decision trace.
    """

    from apps.routing.context import handoff_reason
    from apps.voice_agents.models import VoiceSession

    traces = {
        session.interaction_id: list(session.decision_trace or [])
        async for session in VoiceSession.objects.filter(
            interaction_id__in=list(escalated)
        ).order_by("started_at")
    }

    found = {}
    for row in rows:
        if row.id not in escalated:
            continue

        meta = row.metadata or {}
        text = meta.get("escalation_reason") or handoff_reason(traces.get(row.id, []))
        found[row.id] = (
            meta.get("escalation_reason_key") or classify_reason(text) or "other"
        )

    return found


async def _keys(rows, escalated: set, group_by: GroupBy, zone: ZoneInfo):
    """Each row's group key, and a label per key."""

    labels: dict[str, str] = {}

    def at(row) -> datetime:
        return (row.started_at or row.created_at).astimezone(zone)

    if group_by == GroupBy.CHANNEL:
        keys = {row.id: row.channel for row in rows}
    elif group_by == GroupBy.OUTCOME:
        keys = {row.id: _outcome(row, escalated) for row in rows}
    elif group_by == GroupBy.QUEUE:
        labels = await _queue_names(rows)
        keys = {row.id: str(row.queue_id) if row.queue_id else NONE for row in rows}
    elif group_by in (GroupBy.VOICE_AGENT, GroupBy.VOICE_AGENT_VERSION):
        versions = await _versions(rows)
        keys = {}
        for row in rows:
            found = versions.get(row.id)
            if found is None:
                keys[row.id] = NONE
            elif group_by == GroupBy.VOICE_AGENT:
                keys[row.id] = found[0]
                labels[found[0]] = found[1]
            else:
                keys[row.id] = found[2]
                labels[found[2]] = f"{found[1]} v{found[3]}"
    elif group_by == GroupBy.ESCALATION_REASON:
        reasons = await _reasons(rows, escalated)
        keys = {row.id: reasons.get(row.id, "not_escalated") for row in rows}
        labels = dict(LABELS) | {"not_escalated": "Not escalated"}
    elif group_by in (
        GroupBy.ISSUE_CATEGORY,
        GroupBy.PRIMARY_INTENT,
        GroupBy.SENTIMENT,
    ):
        summaries = await _summaries(rows)
        keys = {
            row.id: (summaries.get(row.id) or {}).get(group_by.value) or NONE
            for row in rows
        }
    elif group_by == GroupBy.HOUR:
        keys = {row.id: f"{at(row).hour:02d}:00" for row in rows}
    else:
        keys = {row.id: at(row).date().isoformat() for row in rows}

    labels.setdefault(NONE, "None")
    return keys, labels


@cached_metric
async def grouped(
    organisation_id, frm, to, *, group_by: str, timezone: str = "UTC", **flags
) -> list[dict]:
    """The figures per group, largest first (in time order for hour and day)."""

    dimension = GroupBy(group_by)
    rows, escalated = await metrics._rows(
        metrics._in_range(organisation_id, frm, to, **flags)
    )
    scores = await metrics._scores([row.id for row in rows])
    keys, labels = await _keys(rows, escalated, dimension, ZoneInfo(timezone))
    groups: dict[str, list] = defaultdict(list)
    for row in rows:
        groups[keys[row.id]].append(row)

    out = [
        {"key": key, "label": labels.get(key, key)}
        | metrics.figures(members, escalated, scores)
        for key, members in groups.items()
    ]

    if dimension in TIME_ORDERED:
        return sorted(out, key=lambda group: group["key"])

    return sorted(out, key=lambda group: group["conversations"], reverse=True)

"""One definition per metric (insights.md §5, INS-50–60), over every row in range."""

from collections import Counter
from datetime import datetime

from django.db.models import Q

from apps.interactions.analytics.reasons import LABELS, classify_reason
from apps.interactions.cache import cached_metric
from apps.interactions.models import (
    Interaction,
    InteractionAssignment,
    QualityEvaluation,
)
from apps.routing.context import handoff_reason
from apps.routing.dispositions import DISPOSITIONS

FINISHED = {
    Interaction.Status.COMPLETED,
    Interaction.Status.ABANDONED,
    Interaction.Status.FAILED,
}
HANDLED = (InteractionAssignment.Status.ACCEPTED, InteractionAssignment.Status.ENDED)
RESOLVED_CODES = {row["code"] for row in DISPOSITIONS if row["counts_as_resolved"]}


def _in_range(
    organisation_id,
    frm: datetime,
    to: datetime,
    *,
    include_simulation=False,
    sample=False,
    voice_agent_id=None,
    version_id=None,
    handled_by_membership_id=None,
    channel=None,
    queue_id=None,
):
    qs = Interaction.objects.filter(organisation_id=organisation_id).filter(
        Q(started_at__gte=frm, started_at__lt=to)
        | Q(started_at__isnull=True, created_at__gte=frm, created_at__lt=to)
    )
    if not include_simulation:
        qs = qs.filter(is_simulation=False)
    # Sample rows (ACT-32) only ever appear in sample mode.
    # exclude(metadata__is_sample=True) alone drops rows without the key (SQL NULL).
    is_sample = Q(metadata__has_key="is_sample") & Q(metadata__is_sample=True)
    qs = qs.filter(is_sample) if sample else qs.exclude(is_sample)
    if voice_agent_id or version_id:
        # STUDIO-50: one agent's (or one version's) conversations.
        from apps.voice_agents.models import VoiceSession

        sessions = VoiceSession.objects.filter(organisation_id=organisation_id)
        if voice_agent_id:
            sessions = sessions.filter(
                voice_agent_version__voice_agent_id=voice_agent_id
            )
        if version_id:
            sessions = sessions.filter(voice_agent_version_id=version_id)
        qs = qs.filter(id__in=sessions.values("interaction_id"))
    if channel:
        qs = qs.filter(channel=channel)
    if queue_id:
        qs = qs.filter(queue_id=queue_id)
    if handled_by_membership_id:
        # One person's own figures (Ask Kora, ASK-SEC-01): the conversations
        # they took, the same rule as the interactions list's "mine" view.
        qs = qs.filter(
            assignments__agent__membership_id=handled_by_membership_id,
            assignments__status__in=HANDLED,
        ).distinct()
    return qs


def ai_outcome(row: Interaction, escalated: bool) -> str | None:
    """resolved | unresolved | customer_left (FLEET-23); a stored outcome wins."""
    stored = (row.metadata or {}).get("ai_outcome")
    if stored in {"resolved", "unresolved", "customer_left"}:
        return stored
    if escalated:
        return None
    if row.status == Interaction.Status.ABANDONED:
        return "customer_left"
    if row.status == Interaction.Status.FAILED:
        return "unresolved"
    if row.status == Interaction.Status.COMPLETED:
        return "resolved"
    return None


def _rate(part: int, whole: int) -> float | None:
    return round(part * 100 / whole, 1) if whole else None


async def _rows(qs):
    rows = [
        row
        async for row in qs.only(
            "id",
            "channel",
            "queue_id",
            "status",
            "started_at",
            "answered_at",
            "ended_at",
            "disposition_code",
            "metadata",
            "created_at",
        )
    ]
    ids = [row.id for row in rows]
    escalated = {
        pk
        async for pk in InteractionAssignment.objects.filter(
            interaction_id__in=ids, status__in=HANDLED
        ).values_list("interaction_id", flat=True)
    }
    return rows, escalated


async def _scores(ids) -> dict:
    """Final quality scores by interaction (INS-59)."""

    scores: dict = {}
    async for interaction_id, score in QualityEvaluation.objects.filter(
        interaction_id__in=ids,
        status=QualityEvaluation.Status.FINAL,
        total_score__isnull=False,
    ).values_list("interaction_id", "total_score"):
        scores.setdefault(interaction_id, []).append(score)
    return scores


def figures(rows, escalated, scores) -> dict:
    """The headline figures for these rows. ``summary`` and every grouped
    figure use this one function, so a group adds up the way Reports does."""

    finished = [row for row in rows if row.status in FINISHED]
    esc_finished = [row for row in finished if row.id in escalated]
    ai_resolved = [
        r
        for r in finished
        if r.id not in escalated and ai_outcome(r, False) == "resolved"
    ]
    abandoned = [
        r
        for r in finished
        if r.id not in escalated
        and (
            r.status == Interaction.Status.ABANDONED
            or ai_outcome(r, False) == "customer_left"
        )
    ]
    human_resolved = [r for r in esc_finished if r.disposition_code in RESOLVED_CODES]
    durations = [
        (r.ended_at - r.answered_at).total_seconds()
        for r in finished
        if r.ended_at and r.answered_at and r.ended_at >= r.answered_at
    ]
    graded = [score for row in rows for score in scores.get(row.id, [])]
    return {
        "conversations": len(rows),  # INS-50
        "finished": len(finished),
        "ai_resolved_rate": _rate(len(ai_resolved), len(finished)),  # INS-51
        "escalated_rate": _rate(len(esc_finished), len(finished)),  # INS-52
        "abandoned_rate": _rate(len(abandoned), len(finished)),  # INS-53
        "human_resolved_rate": _rate(len(human_resolved), len(esc_finished)),  # INS-53a
        "avg_handle_seconds": round(sum(durations) / len(durations), 1)
        if durations
        else None,  # INS-54
        # INS-59: mean final evaluation total; None until something is graded.
        "quality_score": round(sum(graded) / len(graded), 1) if graded else None,
        "quality_scored": len(graded),
        # INS-58: needs per-interaction usage attribution (FLEET-22); not yet.
        "credits_used": None,
    }


@cached_metric
async def summary(organisation_id, frm, to, **flags) -> dict:
    rows, escalated = await _rows(_in_range(organisation_id, frm, to, **flags))
    return figures(rows, escalated, await _scores([row.id for row in rows]))


def delta(current: dict, previous: dict) -> dict:
    out = {}
    for key, value in current.items():
        other = previous.get(key)
        out[key] = (
            round(value - other, 1)
            if isinstance(value, (int, float)) and isinstance(other, (int, float))
            else None
        )
    return out


@cached_metric
async def escalation_reasons(organisation_id, frm, to, **flags) -> list[dict]:
    from apps.voice_agents.models import VoiceSession

    rows, escalated = await _rows(_in_range(organisation_id, frm, to, **flags))
    counts: Counter[str] = Counter()
    examples: dict[str, str] = {}
    samples: dict[str, list[str]] = {}
    traces = {
        session.interaction_id: list(session.decision_trace or [])
        async for session in VoiceSession.objects.filter(
            interaction_id__in=list(escalated)
        ).order_by("started_at")
    }
    for row in rows:
        if row.id not in escalated:
            continue
        meta = row.metadata or {}
        text = meta.get("escalation_reason") or handoff_reason(traces.get(row.id, []))
        key = meta.get("escalation_reason_key") or classify_reason(text) or "other"
        counts[key] += 1
        examples.setdefault(key, text or "")
        bucket = samples.setdefault(key, [])
        if len(bucket) < 5:
            bucket.append(str(row.id))
    return [
        {
            "key": key,
            "label": LABELS.get(key, key),
            "count": count,
            "example": examples.get(key, ""),
            # Replay links and "add to suite" (STUDIO-51).
            "interaction_ids": samples.get(key, []),
        }
        for key, count in counts.most_common()
    ]


@cached_metric
async def by_agent(organisation_id, frm, to, **flags) -> list[dict]:
    from apps.voice_agents.models import VoiceSession

    rows, escalated = await _rows(_in_range(organisation_id, frm, to, **flags))
    by_id = {row.id: row for row in rows}
    groups: dict[str, dict] = {}
    async for session in VoiceSession.objects.filter(
        interaction_id__in=list(by_id)
    ).select_related("voice_agent_version__voice_agent"):
        version = session.voice_agent_version
        if version is None:
            continue
        agent = version.voice_agent
        entry = groups.setdefault(
            str(agent.id), {"agent_id": str(agent.id), "name": agent.name, "rows": {}}
        )
        entry["rows"][session.interaction_id] = by_id[session.interaction_id]
    out = []
    for entry in groups.values():
        rows_ = list(entry.pop("rows").values())
        finished = [r for r in rows_ if r.status in FINISHED]
        esc = [r for r in finished if r.id in escalated]
        resolved = [
            r
            for r in finished
            if r.id not in escalated and ai_outcome(r, False) == "resolved"
        ]
        out.append(
            entry
            | {
                "conversations": len(rows_),
                "ai_resolved_rate": _rate(len(resolved), len(finished)),
                "escalated_rate": _rate(len(esc), len(finished)),
            }
        )
    return sorted(out, key=lambda row: row["conversations"], reverse=True)


@cached_metric
async def by_version(
    organisation_id, frm, to, *, voice_agent_id, **flags
) -> list[dict]:
    """One agent's figures split by the version that handled each conversation."""

    from apps.voice_agents.models import VoiceSession

    rows, escalated = await _rows(
        _in_range(organisation_id, frm, to, voice_agent_id=voice_agent_id, **flags)
    )
    by_id = {row.id: row for row in rows}
    groups: dict[str, dict] = {}
    async for session in VoiceSession.objects.filter(
        interaction_id__in=list(by_id),
        voice_agent_version__voice_agent_id=voice_agent_id,
    ).select_related("voice_agent_version"):
        version = session.voice_agent_version
        entry = groups.setdefault(
            str(version.id),
            {"version_id": str(version.id), "version": version.version, "rows": {}},
        )
        entry["rows"][session.interaction_id] = by_id[session.interaction_id]
    out = []
    for entry in groups.values():
        rows_ = list(entry.pop("rows").values())
        finished = [r for r in rows_ if r.status in FINISHED]
        esc = [r for r in finished if r.id in escalated]
        resolved = [
            r
            for r in finished
            if r.id not in escalated and ai_outcome(r, False) == "resolved"
        ]
        out.append(
            entry
            | {
                "conversations": len(rows_),
                "ai_resolved_rate": _rate(len(resolved), len(finished)),
                "escalated_rate": _rate(len(esc), len(finished)),
            }
        )
    return sorted(out, key=lambda row: row["version"], reverse=True)


@cached_metric
async def tool_errors(organisation_id, frm, to, *, voice_agent_id) -> list[dict]:
    """Tool calls and failures by tool for one agent (STUDIO-50)."""

    from apps.voice_agents.models import VoiceToolInvocation

    counts: dict[str, dict] = {}
    async for name, status in VoiceToolInvocation.objects.filter(
        organisation_id=organisation_id,
        voice_session__voice_agent_version__voice_agent_id=voice_agent_id,
        created_at__gte=frm,
        created_at__lt=to,
    ).values_list("tool_name", "status"):
        entry = counts.setdefault(name, {"tool": name, "calls": 0, "failed": 0})
        entry["calls"] += 1
        if status == VoiceToolInvocation.Status.FAILED:
            entry["failed"] += 1
    return [
        entry | {"error_rate": _rate(entry["failed"], entry["calls"])}
        for entry in sorted(counts.values(), key=lambda e: e["calls"], reverse=True)
    ]


@cached_metric
async def series(organisation_id, frm, to, *, buckets: int, **flags) -> dict:
    """The headline figures split into equal time buckets, oldest first, for
    sparklines (M11, MOB-BE-52). Same definitions as ``summary``; a bucket with
    nothing finished has no rate (``None``), never a made-up zero."""

    rows, escalated = await _rows(_in_range(organisation_id, frm, to, **flags))
    width = (to - frm) / buckets
    groups: list[list[Interaction]] = [[] for _ in range(buckets)]
    for row in rows:
        at = row.started_at or row.created_at
        groups[min(int((at - frm) / width), buckets - 1)].append(row)

    def rates(group: list[Interaction]) -> tuple[float | None, float | None]:
        finished = [r for r in group if r.status in FINISHED]
        esc = [r for r in finished if r.id in escalated]
        resolved = [
            r
            for r in finished
            if r.id not in escalated and ai_outcome(r, False) == "resolved"
        ]
        return (
            _rate(len(resolved), len(finished)),
            _rate(len(esc), len(finished)),
        )

    pairs = [rates(group) for group in groups]
    return {
        "conversations": [len(group) for group in groups],
        "ai_resolved_rate": [pair[0] for pair in pairs],
        "escalated_rate": [pair[1] for pair in pairs],
    }

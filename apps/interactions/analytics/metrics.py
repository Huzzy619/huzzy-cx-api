"""One definition per metric (insights.md §5, INS-50–60), over every row in range.

The database does the counting: a busy workspace has tens of thousands of
conversations in a month, and reading them all into Python held up every other
request on the process (load test, 26 December 2026).
"""

from collections import Counter
from datetime import datetime, timedelta
from typing import NamedTuple
from uuid import UUID

from django.db.models import (
    BooleanField,
    Case,
    CharField,
    Count,
    DurationField,
    Exists,
    ExpressionWrapper,
    F,
    FloatField,
    IntegerField,
    OuterRef,
    Q,
    Sum,
    Value,
    When,
)
from django.db.models.fields.json import KT
from django.db.models.functions import Coalesce, Extract, Floor

from apps.interactions.analytics.reasons import LABELS, classify_reason
from apps.interactions.cache import cached_metric
from apps.interactions.models import (
    Interaction,
    InteractionAssignment,
    QualityEvaluation,
)
from apps.interactions.origin import DIRECT_CALL, is_direct_call
from apps.routing.context import handoff_reason
from apps.routing.dispositions import DISPOSITIONS

FINISHED = {
    Interaction.Status.COMPLETED,
    Interaction.Status.ABANDONED,
    Interaction.Status.FAILED,
}
HANDLED = (InteractionAssignment.Status.ACCEPTED, InteractionAssignment.Status.ENDED)
AI_OUTCOMES = ("resolved", "unresolved", "customer_left")
# What a finished conversation without a stored outcome counts as.
OUTCOME_BY_STATUS = {
    Interaction.Status.ABANDONED: "customer_left",
    Interaction.Status.FAILED: "unresolved",
    Interaction.Status.COMPLETED: "resolved",
}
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
    """Conversations in a period with the report's filters applied.

    Every metric starts here, so they all count the same rows. Conversations that
    never started are placed by when they were created. Practice runs are left out
    by default, and sample data is shown alone or not at all.
    """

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


def ai_outcome(row, escalated: bool) -> str | None:
    """resolved | unresolved | customer_left (FLEET-23); a stored outcome wins."""

    stored = (row.metadata or {}).get("ai_outcome")
    if stored in AI_OUTCOMES:
        return stored
    if escalated:
        return None

    return OUTCOME_BY_STATUS.get(row.status)


def _rate(part: int, whole: int) -> float | None:
    return round(part * 100 / whole, 1) if whole else None


class Row(NamedTuple):
    """The few columns of a conversation the grouped figures need."""

    id: UUID
    channel: str
    queue_id: UUID | None
    status: str
    started_at: datetime | None
    answered_at: datetime | None
    ended_at: datetime | None
    disposition_code: str
    metadata: dict | None
    created_at: datetime


async def _rows(qs) -> tuple[list[Row], set]:
    """Every conversation in ``qs``, for splits the database cannot do.

    This costs time for each conversation. Headline figures use ``_facts``.
    """

    rows = [Row(*values) async for values in qs.values_list(*Row._fields)]
    # A person took a direct call from the start; that is not an escalation.
    ids = [row.id for row in rows if not is_direct_call(row)]
    escalated = {
        pk
        async for pk in InteractionAssignment.objects.filter(
            interaction_id__in=ids, status__in=HANDLED
        ).values_list("interaction_id", flat=True)
    }

    return rows, escalated


def _flag(condition) -> Case:
    """``condition`` as true or false, never SQL NULL."""

    return Case(When(condition, then=True), default=False, output_field=BooleanField())


def _facts(qs):
    """``qs`` with what the figures ask about each conversation, worked out in
    the database: the same rules as ``is_direct_call`` and ``ai_outcome``."""

    if qs.query.distinct:
        # One row per conversation, so grouping cannot count one twice.
        qs = Interaction.objects.filter(pk__in=qs.order_by().values("pk"))

    handled = InteractionAssignment.objects.filter(
        interaction_id=OuterRef("pk"), status__in=HANDLED
    )
    stored = [
        When(metadata__ai_outcome=outcome, then=Value(outcome))
        for outcome in AI_OUTCOMES
    ]

    return qs.annotate(
        is_finished=_flag(Q(status__in=FINISHED)),
        is_direct=_flag(Q(metadata__origin=DIRECT_CALL)),
        outcome=Case(
            *stored,
            *(
                When(status=status, then=Value(outcome))
                for status, outcome in OUTCOME_BY_STATUS.items()
            ),
            default=Value(""),
            output_field=CharField(),
        ),
    ).annotate(
        # A person took a direct call from the start; that is not an escalation.
        is_escalated=_flag(Q(is_direct=False) & Exists(handled))
    )


def _count(**conditions) -> Count:
    return Count("pk", filter=Q(**conditions), distinct=True)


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


def _headline(
    *,
    conversations: int,
    finished: int,
    ai_finished: int,
    escalated: int,
    ai_resolved: int,
    abandoned: int,
    human_resolved: int,
    handled: int,
    handle_seconds: float,
    scored: int,
    score_total: float,
) -> dict:
    """The headline figures from their counts. Every caller uses this one
    function, so a group adds up the way Reports does."""

    return {
        "conversations": conversations,  # INS-50
        "finished": finished,
        "ai_resolved_rate": _rate(ai_resolved, ai_finished),  # INS-51
        "escalated_rate": _rate(escalated, ai_finished),  # INS-52
        "abandoned_rate": _rate(abandoned, ai_finished),  # INS-53
        "human_resolved_rate": _rate(human_resolved, escalated),  # INS-53a
        "avg_handle_seconds": round(handle_seconds / handled, 1)
        if handled
        else None,  # INS-54
        # INS-59: mean final evaluation total; None until something is graded.
        "quality_score": round(score_total / scored, 1) if scored else None,
        "quality_scored": scored,
        # INS-58: needs per-interaction usage attribution (FLEET-22); not yet.
        "credits_used": None,
    }


def figures(rows, escalated, scores) -> dict:
    """The headline figures for rows already in memory (``breakdown``).
    ``summary`` counts the same things in the database; a test keeps the two
    the same."""

    finished = [row for row in rows if row.status in FINISHED]
    # Rates about the AI leave out calls a person placed: no AI was on them.
    ai_finished = [row for row in finished if not is_direct_call(row)]
    esc_finished = [row for row in ai_finished if row.id in escalated]
    alone = [row for row in ai_finished if row.id not in escalated]

    durations = [
        (r.ended_at - r.answered_at).total_seconds()
        for r in finished
        if r.ended_at and r.answered_at and r.ended_at >= r.answered_at
    ]

    graded = [score for row in rows for score in scores.get(row.id, [])]

    return _headline(
        conversations=len(rows),
        finished=len(finished),
        ai_finished=len(ai_finished),
        escalated=len(esc_finished),
        ai_resolved=sum(ai_outcome(r, False) == "resolved" for r in alone),
        abandoned=sum(
            r.status == Interaction.Status.ABANDONED
            or ai_outcome(r, False) == "customer_left"
            for r in alone
        ),
        human_resolved=sum(r.disposition_code in RESOLVED_CODES for r in esc_finished),
        handled=len(durations),
        handle_seconds=sum(durations),
        scored=len(graded),
        score_total=sum(graded),
    )


@cached_metric
async def summary(organisation_id, frm, to, **flags) -> dict:
    qs = _in_range(organisation_id, frm, to, **flags)
    ai = Q(is_finished=True, is_direct=False)
    alone = ai & Q(is_escalated=False)
    answered = Q(is_finished=True, ended_at__gte=F("answered_at"))
    counts = await _facts(qs).aaggregate(
        conversations=Count("pk"),
        finished=Count("pk", filter=Q(is_finished=True)),
        ai_finished=Count("pk", filter=ai),
        escalated=Count("pk", filter=ai & Q(is_escalated=True)),
        ai_resolved=Count("pk", filter=alone & Q(outcome="resolved")),
        abandoned=Count(
            "pk",
            filter=alone
            & (Q(status=Interaction.Status.ABANDONED) | Q(outcome="customer_left")),
        ),
        human_resolved=Count(
            "pk",
            filter=ai & Q(is_escalated=True, disposition_code__in=RESOLVED_CODES),
        ),
        handled=Count("pk", filter=answered),
        handle_time=Sum(F("ended_at") - F("answered_at"), filter=answered),
    )

    handle_time = counts.pop("handle_time") or timedelta()

    graded = await QualityEvaluation.objects.filter(
        interaction_id__in=qs.order_by().values("pk"),
        status=QualityEvaluation.Status.FINAL,
        total_score__isnull=False,
    ).aaggregate(scored=Count("pk"), score_total=Sum("total_score", default=0.0))

    return _headline(**counts, **graded, handle_seconds=handle_time.total_seconds())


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
    """Why conversations went to a person, most common first.

    Older rows have no saved reason, so it is read from the agent's decision trace.
    Each group keeps up to five conversations as examples.
    """

    from apps.voice_agents.models import VoiceSession

    escalated = _facts(_in_range(organisation_id, frm, to, **flags)).filter(
        is_escalated=True
    )
    rows = [
        row
        async for row in escalated.values_list(
            "pk",
            KT("metadata__escalation_reason"),
            KT("metadata__escalation_reason_key"),
        )
    ]

    # Only a conversation without a stored reason needs its (large) trace.
    untold = [pk for pk, reason, _ in rows if not reason]
    traces = {
        interaction_id: list(trace or [])
        async for interaction_id, trace in VoiceSession.objects.filter(
            interaction_id__in=untold
        )
        .order_by("started_at")
        .values_list("interaction_id", "decision_trace")
    }

    counts: Counter[str] = Counter()
    examples: dict[str, str] = {}
    samples: dict[str, list[str]] = {}
    for pk, reason, reason_key in rows:
        text = reason or handoff_reason(traces.get(pk, []))
        key = reason_key or classify_reason(text) or "other"
        counts[key] += 1
        examples.setdefault(key, text or "")
        bucket = samples.setdefault(key, [])
        if len(bucket) < 5:
            bucket.append(str(pk))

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


async def _by_version(facts, *columns: str, voice_agent_id=None) -> list[dict]:
    """Counts of ``facts`` grouped by columns of the agent version that handled
    each conversation. Two sessions with one version count once."""

    version = "voice_sessions__voice_agent_version"
    only = {"voice_sessions__archived_at": None, f"{version}__isnull": False}

    if voice_agent_id:
        only[f"{version}__voice_agent_id"] = voice_agent_id

    facts = facts.filter(**only)
    grouped = (
        facts.order_by()
        .values(*(f"{version}{column}" for column in columns))
        .annotate(
            conversations=_count(),
            finished=_count(is_finished=True),
            escalated=_count(is_finished=True, is_escalated=True),
            resolved=_count(is_finished=True, is_escalated=False, outcome="resolved"),
        )
    )

    return [
        {column: row[f"{version}{column}"] for column in columns}
        | {
            "conversations": row["conversations"],
            "ai_resolved_rate": _rate(row["resolved"], row["finished"]),
            "escalated_rate": _rate(row["escalated"], row["finished"]),
        }
        async for row in grouped
    ]


@cached_metric
async def by_agent(organisation_id, frm, to, **flags) -> list[dict]:
    facts = _facts(_in_range(organisation_id, frm, to, **flags))
    agent_id, name = "__voice_agent_id", "__voice_agent__name"
    out = [
        {"agent_id": str(row.pop(agent_id)), "name": row.pop(name)} | row
        for row in await _by_version(facts, agent_id, name)
    ]

    return sorted(out, key=lambda row: (-row["conversations"], row["name"]))


@cached_metric
async def by_version(
    organisation_id, frm, to, *, voice_agent_id, **flags
) -> list[dict]:
    """One agent's figures split by the version that handled each conversation."""

    facts = _facts(
        _in_range(organisation_id, frm, to, voice_agent_id=voice_agent_id, **flags)
    )
    rows = await _by_version(facts, "_id", "__version", voice_agent_id=voice_agent_id)
    out = [
        {"version_id": str(row.pop("_id")), "version": row.pop("__version")} | row
        for row in rows
    ]

    return sorted(out, key=lambda row: row["version"], reverse=True)


@cached_metric
async def tool_errors(organisation_id, frm, to, *, voice_agent_id) -> list[dict]:
    """Tool calls and failures by tool for one agent (STUDIO-50)."""

    from apps.voice_agents.models import VoiceToolInvocation

    tools = (
        VoiceToolInvocation.objects.filter(
            organisation_id=organisation_id,
            voice_session__voice_agent_version__voice_agent_id=voice_agent_id,
            created_at__gte=frm,
            created_at__lt=to,
        )
        .order_by()
        .values("tool_name")
        .annotate(
            calls=Count("pk"),
            failed=Count("pk", filter=Q(status=VoiceToolInvocation.Status.FAILED)),
        )
    )
    return [
        {
            "tool": row["tool_name"],
            "calls": row["calls"],
            "failed": row["failed"],
            "error_rate": _rate(row["failed"], row["calls"]),
        }
        async for row in tools.order_by("-calls", "tool_name")
    ]


@cached_metric
async def series(organisation_id, frm, to, *, buckets: int, **flags) -> dict:
    """The headline figures split into equal time buckets, oldest first, for
    sparklines (M11, MOB-BE-52). Same definitions as ``summary``; a bucket with
    nothing finished has no rate (``None``), never a made-up zero."""

    width = (to - frm) / buckets
    since = ExpressionWrapper(
        Coalesce("started_at", "created_at") - Value(frm), output_field=DurationField()
    )
    ai = {"is_finished": True, "is_direct": False}
    grouped = (
        _facts(_in_range(organisation_id, frm, to, **flags))
        .annotate(
            bucket=Floor(
                Extract(since, "epoch", output_field=FloatField())
                / width.total_seconds(),
                output_field=IntegerField(),
            )
        )
        .order_by()
        .values("bucket")
        .annotate(
            conversations=_count(),
            finished=_count(**ai),
            escalated=_count(**ai, is_escalated=True),
            resolved=_count(**ai, is_escalated=False, outcome="resolved"),
        )
    )

    totals = [Counter[str]() for _ in range(buckets)]
    async for row in grouped:
        bucket = min(row.pop("bucket"), buckets - 1)
        totals[bucket].update(row)

    return {
        "conversations": [total["conversations"] for total in totals],
        "ai_resolved_rate": [_rate(t["resolved"], t["finished"]) for t in totals],
        "escalated_rate": [_rate(t["escalated"], t["finished"]) for t in totals],
    }

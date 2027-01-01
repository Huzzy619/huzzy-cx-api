"""``metrics.summary`` counts in the database; ``metrics.figures`` counts rows in
memory for the splits. Both must give the same answer for the same rows."""

import itertools
from datetime import timedelta

import pytest
from django.utils import timezone

from apps.interactions.analytics import breakdown, metrics
from apps.interactions.models import (
    Interaction,
    InteractionAssignment,
    QualityEvaluation,
)
from testkit import factories

pytestmark = [pytest.mark.integration, pytest.mark.django_db]

NOW = timezone.now()
START, END = NOW - timedelta(days=2), NOW - timedelta(days=1)
METADATA = (
    {},
    {"origin": "direct_call"},
    {"ai_outcome": "resolved"},
    {"ai_outcome": "customer_left"},
    {"ai_outcome": "something_else"},
    {"is_sample": False, "ai_outcome": "unresolved"},
)
HANDED = (
    None,
    InteractionAssignment.Status.ENDED,
    InteractionAssignment.Status.OFFERED,
)
STATUSES = (
    Interaction.Status.COMPLETED,
    Interaction.Status.ABANDONED,
    Interaction.Status.FAILED,
    Interaction.Status.IN_PROGRESS,
)


async def _mixed(organisation, contact_centre, channel_connection):
    """Every combination of status, metadata and assignment."""

    membership = await factories.MembershipFactory.create(organisation=organisation)
    agent = await factories.AgentProfileFactory.create(
        organisation=organisation, membership=membership
    )

    rows = await Interaction.objects.abulk_create(
        [
            Interaction(
                organisation=organisation,
                contact_centre=contact_centre,
                channel_connection=channel_connection,
                provider_call_id=f"mixed-{n}",
                channel="voice",
                direction="inbound",
                status=status,
                metadata=metadata,
                # Some never started, and are placed by when they were created.
                started_at=None if n % 7 == 0 else START + timedelta(minutes=n * 15),
                answered_at=START if n % 3 else None,
                ended_at=START + timedelta(seconds=n * 11.5) if n % 5 else None,
                disposition_code=("resolved", "follow_up", "")[n % 3],
            )
            for n, (status, metadata, _) in enumerate(
                itertools.product(STATUSES, METADATA, HANDED)
            )
        ]
    )

    await Interaction.objects.filter(started_at=None).aupdate(
        created_at=START + timedelta(hours=3)
    )
    handed = [h for _, _, h in itertools.product(STATUSES, METADATA, HANDED)]
    for n, (row, status) in enumerate(zip(rows, handed, strict=True)):
        # Two assignments must not count a conversation twice.
        for _ in range(2 if status else 0):
            await InteractionAssignment.objects.acreate(
                interaction=row, status=status, agent=agent
            )
        if n % 4 == 0:
            await QualityEvaluation.objects.acreate(
                organisation=organisation,
                interaction=row,
                rubric_key="service-v1",
                total_score=n + 0.5,
                status="final" if n % 8 else "draft",
            )

    return membership


async def _in_memory(qs) -> dict:
    rows, escalated = await metrics._rows(qs)
    return metrics.figures(rows, escalated, await metrics._scores([r.id for r in rows]))


async def test_summary_matches_the_rows(
    organisation, contact_centre, channel_connection
):
    await _mixed(organisation, contact_centre, channel_connection)
    expected = await _in_memory(metrics._in_range(organisation.id, START, END))
    assert expected["conversations"] == 72
    assert None not in {v for k, v in expected.items() if k != "credits_used"}
    assert await metrics.summary(organisation.id, START, END) == expected


async def test_one_persons_summary_matches_the_rows(
    organisation, contact_centre, channel_connection
):
    mixed = await _mixed(organisation, contact_centre, channel_connection)
    mine = {"handled_by_membership_id": mixed.id}
    expected = await _in_memory(metrics._in_range(organisation.id, START, END, **mine))
    assert expected["conversations"] == 24
    assert await metrics.summary(organisation.id, START, END, **mine) == expected


async def test_an_empty_range_has_no_rates(organisation):
    figures = await metrics.summary(organisation.id, START, END)
    assert figures == await _in_memory(metrics._in_range(organisation.id, START, END))
    assert figures["conversations"] == 0
    assert figures["ai_resolved_rate"] is None


async def test_groups_and_series_add_up_to_the_summary(
    organisation, contact_centre, channel_connection
):
    await _mixed(organisation, contact_centre, channel_connection)
    total = await metrics.summary(organisation.id, START, END)
    groups = await breakdown.grouped(organisation.id, START, END, group_by="outcome")
    series = await metrics.series(organisation.id, START, END, buckets=8)
    assert sum(g["conversations"] for g in groups) == total["conversations"]
    assert sum(series["conversations"]) == total["conversations"]
    one = await metrics.series(organisation.id, START, END, buckets=1)
    assert one["ai_resolved_rate"] == [total["ai_resolved_rate"]]
    assert one["escalated_rate"] == [total["escalated_rate"]]

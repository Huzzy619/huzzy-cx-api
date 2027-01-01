"""S27: analytics over every row in range, one definition per metric."""

from datetime import timedelta
from urllib.parse import urlencode

import pytest
from django.test import override_settings
from django.utils import timezone

from apps.interactions.analytics.reasons import classify_reason
from apps.interactions.models import Interaction, InteractionAssignment
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient
from testkit.tokens import aissue_hs256_token

pytestmark = pytest.mark.integration

SECRET = "s27-analytics-test-secret-32b"
AUTH = dict(
    AUTH_JWT_SECRET=SECRET, AUTH_TOKEN_SECRET=SECRET, AUTH_JWT_ALGORITHM="HS256"
)


@pytest.fixture
def queue(db, organisation, contact_centre):
    return factories.QueueFactory(
        organisation=organisation, contact_centre=contact_centre
    )


async def _seed(organisation, contact_centre, channel_connection, queue, *, when):
    agent = await factories.AgentProfileFactory.create(organisation=organisation)
    rows = []

    async def make(
        status,
        *,
        escalate=False,
        disposition="",
        reason=None,
        simulation=False,
        seconds=120,
    ):
        row = await factories.InteractionFactory.create(
            organisation=organisation,
            contact_centre=contact_centre,
            channel_connection=channel_connection,
            queue=queue,
            status=status,
            is_simulation=simulation,
            started_at=when,
            answered_at=when,
            ended_at=when + timedelta(seconds=seconds),
            disposition_code=disposition,
        )

        if escalate:
            await InteractionAssignment.objects.acreate(
                interaction=row,
                agent=agent,
                queue=queue,
                status=InteractionAssignment.Status.ENDED,
            )

        if reason:
            await factories.VoiceSessionFactory.create(
                organisation=organisation,
                interaction=row,
                room_name=f"r-{row.id}",
                decision_trace=[{"handoff_reason": reason}],
            )

        rows.append(row)
        return row

    for _ in range(6):
        await make(Interaction.Status.COMPLETED, seconds=60)

    await make(
        Interaction.Status.COMPLETED,
        escalate=True,
        disposition="resolved",
        reason="customer_asked_for_a_person",
    )

    await make(
        Interaction.Status.COMPLETED,
        escalate=True,
        disposition="no_action",
        reason="customer asked to speak to a human",
    )

    await make(
        Interaction.Status.COMPLETED,
        escalate=True,
        disposition="follow_up",
        reason="refund over the AI limit",
    )

    await make(Interaction.Status.ABANDONED)
    await make(
        Interaction.Status.COMPLETED, simulation=True
    )  # never counted by default

    return rows


async def _client(organisation, role="owner"):
    user = await factories.UserFactory.create()
    await factories.MembershipFactory.create(
        organisation=organisation, user=user, role=role
    )
    token = await aissue_hs256_token(
        subject=str(user.pk), organisation_id=str(organisation.id), secret=SECRET
    )

    return AuthenticatedTestAsyncClient(token=token)


def test_reason_taxonomy():
    assert classify_reason("customer_asked_for_a_person") == "asked_for_person"
    assert classify_reason("Customer asked to speak to a human") == "asked_for_person"
    assert classify_reason("refund over the AI limit") == "over_ai_limit"
    assert classify_reason("ID&V failed twice") == "idv_failed"
    assert classify_reason("something else entirely") == "other"
    assert classify_reason(None) is None


@override_settings(**AUTH)
async def test_summary_metrics_follow_the_definitions(
    db, organisation, contact_centre, channel_connection, queue
):
    now = timezone.now()
    await _seed(
        organisation,
        contact_centre,
        channel_connection,
        queue,
        when=now - timedelta(hours=1),
    )

    client = await _client(organisation)
    frm = (now - timedelta(days=1)).isoformat()
    to = now.isoformat()
    response = await client.get(
        f"/api/v1/{organisation.id}/analytics/summary"
        + "?"
        + urlencode({"from": frm, "to": to})
    )

    assert response.status_code == 200, response.content
    m = response.json()["current"]
    assert m["conversations"] == 10  # simulation excluded (INS-50)
    assert m["ai_resolved_rate"] == 60.0  # INS-51
    assert m["escalated_rate"] == 30.0  # INS-52
    assert m["abandoned_rate"] == 10.0  # INS-53
    assert (
        m["human_resolved_rate"] == 66.7
    )  # INS-53a: resolved + no_action of 3 escalated
    assert m["avg_handle_seconds"] == pytest.approx((6 * 60 + 4 * 120) / 10)  # INS-54

    with_sim = await client.get(
        f"/api/v1/{organisation.id}/analytics/summary"
        + "?"
        + urlencode({"from": frm, "to": to, "include_simulation": "true"})
    )

    assert with_sim.json()["current"]["conversations"] == 11


@override_settings(**AUTH)
async def test_compare_previous_period_and_reasons(
    db, organisation, contact_centre, channel_connection, queue
):
    now = timezone.now()
    await _seed(
        organisation,
        contact_centre,
        channel_connection,
        queue,
        when=now - timedelta(hours=1),
    )

    await _seed(
        organisation,
        contact_centre,
        channel_connection,
        queue,
        when=now - timedelta(days=1, hours=1),
    )

    client = await _client(organisation)

    params = {
        "from": (now - timedelta(days=1)).isoformat(),
        "to": now.isoformat(),
        "compare": "previous",
    }

    body = (
        await client.get(
            f"/api/v1/{organisation.id}/analytics/summary" + "?" + urlencode(params)
        )
    ).json()

    assert body["current"]["conversations"] == 10
    assert body["previous"]["conversations"] == 10
    assert body["delta"]["conversations"] == 0

    reasons = (
        await client.get(
            f"/api/v1/{organisation.id}/analytics/escalation-reasons"
            + "?"
            + urlencode(params)
        )
    ).json()

    top = reasons["items"][0]
    assert top["key"] == "asked_for_person" and top["count"] == 2
    assert {row["key"] for row in reasons["items"]} == {
        "asked_for_person",
        "over_ai_limit",
    }


@override_settings(**AUTH)
async def test_agents_cannot_read_org_analytics(db, organisation):
    client = await _client(organisation, role="agent")
    response = await client.get(f"/api/v1/{organisation.id}/analytics/summary")
    assert response.status_code == 403


@override_settings(**AUTH)
async def test_quality_score_is_the_mean_of_final_grades_only(
    db, organisation, contact_centre, channel_connection, queue
):
    from apps.interactions.models import QualityEvaluation

    now = timezone.now()
    rows = await _seed(
        organisation,
        contact_centre,
        channel_connection,
        queue,
        when=now - timedelta(hours=1),
    )

    client = await _client(organisation)

    def summary_url(to):
        # Live figures are kept for a minute, so each read asks for its own range.
        query = urlencode(
            {"from": (now - timedelta(days=1)).isoformat(), "to": to.isoformat()}
        )
        return f"/api/v1/{organisation.id}/analytics/summary?{query}"

    url = summary_url(now)
    empty = (await client.get(url)).json()["current"]
    assert empty["quality_score"] is None  # INS-59: no grades -> no number
    assert empty["quality_scored"] == 0

    for row, score, status in (
        (rows[0], 80, "final"),
        (rows[1], 60, "final"),
        (rows[2], None, "failed"),
        (rows[10], 10, "final"),  # simulation: excluded by default
    ):
        await QualityEvaluation.objects.acreate(
            organisation=organisation,
            interaction=row,
            rubric_key="service-v1",
            total_score=score,
            status=status,
        )

    url = summary_url(now + timedelta(minutes=1))
    m = (await client.get(url)).json()["current"]
    assert m["quality_score"] == 70.0
    assert m["quality_scored"] == 2
